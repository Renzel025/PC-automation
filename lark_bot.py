import os
import json
import time
import requests
from datetime import datetime
from dotenv import load_dotenv
from sheet_updater import update_shift_results, get_current_shift_prefix

load_dotenv()

LARK_APP_ID = os.getenv("LARK_APP_ID")
LARK_APP_SECRET = os.getenv("LARK_APP_SECRET")

# Separate Folder Tokens
LARK_RECORDINGS_FOLDER_TOKEN = os.getenv("LARK_RECORDINGS_FOLDER_TOKEN") or os.getenv("LARK_FOLDER_TOKEN")
LARK_REPORT_FOLDER_TOKEN = os.getenv("LARK_REPORT_FOLDER_TOKEN") or os.getenv("LARK_FOLDER_TOKEN")

LARK_CHAT_ID = os.getenv("LARK_CHAT_ID")
LARK_WEBHOOK_URL = os.getenv("LARK_WEBHOOK_URL")

# EKYC Wiki Instructions Link - no real default; must be set in .env
LARK_EKYC_URL = os.getenv("LARK_EKYC_URL", "")

# Lark Open Platform Base URL & Domain - LARK_BASE_URL is Lark's own public API,
# same for everyone; LARK_DOMAIN is your tenant's real domain and must come from .env
LARK_BASE_URL = os.getenv("LARK_BASE_URL", "https://open.larksuite.com")
LARK_DOMAIN = os.getenv("LARK_DOMAIN", "")


class LarkBot:
    def __init__(
        self,
        app_id=None,
        app_secret=None,
        video_folder_token=None,
        report_folder_token=None,
        chat_id=None,
        ekyc_url=None,
        webhook_url=None
    ):
        self.app_id = app_id or LARK_APP_ID
        self.app_secret = app_secret or LARK_APP_SECRET
        self.video_folder_token = video_folder_token or LARK_RECORDINGS_FOLDER_TOKEN
        self.report_folder_token = report_folder_token or LARK_REPORT_FOLDER_TOKEN
        self.chat_id = chat_id or LARK_CHAT_ID
        self.ekyc_url = ekyc_url or LARK_EKYC_URL
        self.webhook_url = webhook_url or LARK_WEBHOOK_URL
        self.tenant_access_token = None

    def get_tenant_access_token(self):
        """Fetches tenant_access_token using Lark App ID and Secret."""
        if not self.app_id or not self.app_secret:
            raise ValueError("[Lark] Missing LARK_APP_ID or LARK_APP_SECRET in environment variables!")

        url = f"{LARK_BASE_URL}/open-apis/auth/v3/tenant_access_token/internal"
        headers = {"Content-Type": "application/json; charset=utf-8"}
        payload = {
            "app_id": self.app_id,
            "app_secret": self.app_secret
        }

        response = requests.post(url, headers=headers, json=payload, timeout=15)
        data = response.json()

        if data.get("code") != 0:
            raise RuntimeError(f"[Lark] Failed to get tenant_access_token: {data.get('msg')} (code: {data.get('code')})")

        self.tenant_access_token = data.get("tenant_access_token")
        return self.tenant_access_token

    def _upload_daily_report(self, excel_path):
        """
        Keeps a single remote report doc per calendar day instead of piling up a
        new file every 2-hour run: if today's report was already uploaded earlier
        today, deletes that old copy first, then uploads the current (cumulative)
        local workbook as its replacement. A new day starts a fresh doc.
        """
        state_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloaded_files", "lark_report_state.json")
        today_str = datetime.now().strftime("%Y-%m-%d")

        state = {}
        if os.path.exists(state_file):
            try:
                with open(state_file, "r") as f:
                    state = json.load(f)
            except Exception as e:
                print(f"[Lark] Warning: Could not read report state file: {e}")

        if state.get("date") == today_str and state.get("delete_token"):
            if not self.tenant_access_token:
                self.get_tenant_access_token()
            print(f"[Lark] Replacing today's existing report ({state['delete_token']})...")
            self._delete_file(state["delete_token"], file_type="sheet")

        token, doc_type, delete_token = self.upload_file_to_drive(excel_path, folder_token=self.report_folder_token, convert_to_sheet=True)

        try:
            os.makedirs(os.path.dirname(state_file), exist_ok=True)
            with open(state_file, "w") as f:
                json.dump({"date": today_str, "token": token, "doc_type": doc_type, "delete_token": delete_token}, f)
        except Exception as e:
            print(f"[Lark] Warning: Could not save report state file: {e}")

        return token, doc_type, delete_token

    def _get_sheet_id_for_tab(self, spreadsheet_obj_token, tab_title):
        """
        Looks up the internal sheet_id for a tab by its title, so the notification
        link can deep-link straight to the current shift's tab instead of just the
        spreadsheet's default view. Needs the underlying obj_token (delete_token),
        not the wiki display token - the Sheets API lives in the Drive namespace.
        """
        if not tab_title:
            return None
        try:
            url = f"{LARK_BASE_URL}/open-apis/sheets/v3/spreadsheets/{spreadsheet_obj_token}/sheets/query"
            headers = {"Authorization": f"Bearer {self.tenant_access_token}"}
            res = requests.get(url, headers=headers, timeout=15).json()
            if res.get("code") != 0:
                print(f"[Lark] Warning: Could not query sheet tabs: {res.get('msg')}")
                return None
            for sheet in res.get("data", {}).get("sheets", []):
                if sheet.get("title") == tab_title or sheet.get("title", "").startswith(tab_title):
                    return sheet.get("sheet_id")
        except Exception as e:
            print(f"[Lark] Warning: Sheet tab lookup failed: {e}")
        return None

    def _wait_for_stable_file_size(self, file_path, checks=3, interval=0.5, max_wait=15):
        """
        Polls the file's size until it stops changing across `checks` consecutive
        reads, confirming the writer (e.g. ffmpeg finalizing a recording) is
        actually done rather than just recently exited. Best-effort - if the
        size never stabilizes within max_wait, proceeds anyway with a warning
        rather than blocking the upload indefinitely.
        """
        stable_count = 0
        last_size = -1
        elapsed = 0
        while elapsed < max_wait:
            try:
                size = os.path.getsize(file_path)
            except OSError:
                return
            if size == last_size:
                stable_count += 1
                if stable_count >= checks:
                    return
            else:
                stable_count = 0
            last_size = size
            time.sleep(interval)
            elapsed += interval
        print(f"[Lark] Warning: File size for '{os.path.basename(file_path)}' did not stabilize within {max_wait}s, uploading anyway.")

    def upload_file_to_drive(self, file_path, folder_token, convert_to_sheet=False):
        """
        Uploads a file to a specific Lark Drive / Wiki folder token.
        Automatically detects parent_type ('wiki' or 'explorer').

        Returns (display_token, doc_type, delete_token). doc_type is "file" normally,
        "sheet" or "wiki" when convert_to_sheet=True and the conversion succeeded.
        delete_token is what the Drive delete API actually needs - for a Wiki-mounted
        result, that differs from display_token (see _convert_to_sheet).

        If convert_to_sheet=True, the raw upload is converted into a native
        Lark Sheet afterward (via the Import Task API) and the raw copy is
        deleted, so only the converted Sheet remains in the folder. If
        conversion fails for any reason, the raw file_token is kept instead
        so the upload isn't lost.
        """
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"[Lark] File not found: {file_path}")

        if not folder_token:
            print(f"[Lark] Notice: No destination folder token provided for '{os.path.basename(file_path)}'. Skipping upload.")
            return None, None, None

        if not self.tenant_access_token:
            self.get_tenant_access_token()

        # ffmpeg's SIGINT-triggered shutdown can still be flushing the MP4
        # trailer for a moment after the process itself appears to have died -
        # stop_external_recorder() only waits for the PROCESS to exit, not for
        # the file to stop changing. Uploading before it's stable causes Lark
        # to reject it: "actual size is inconsistent with the parameter
        # declaration size" (code 1062009), since the size read here no longer
        # matches what's actually on disk by the time the bytes are sent.
        self._wait_for_stable_file_size(file_path)

        file_size = os.path.getsize(file_path)
        file_name = os.path.basename(file_path)
        print(f"[Lark] Uploading '{file_name}' ({file_size / (1024 * 1024):.2f} MB) to folder token '{folder_token}'...")

        file_token = None
        # Try parent_type='wiki' first, then 'explorer'
        for parent_type in ["wiki", "explorer"]:
            try:
                if file_size < 20 * 1024 * 1024:
                    file_token = self._upload_all(file_path, file_name, file_size, folder_token, parent_type=parent_type)
                else:
                    file_token = self._upload_chunked(file_path, file_name, file_size, folder_token, parent_type=parent_type)
                break
            except Exception as e:
                # If wiki failed with invalid type, try explorer; if permission issue, log error
                if parent_type == "wiki":
                    continue
                raise e

        if convert_to_sheet and file_token:
            try:
                display_token, doc_type, delete_token = self._convert_to_sheet(file_token, file_name, folder_token)
                if display_token:
                    return display_token, doc_type, delete_token
            except Exception as e:
                print(f"[Lark] Warning: Convert to native Sheet failed, keeping raw '{file_name}' as-is. ({e})")

        return file_token, "file", file_token

    def _resolve_wiki_space(self, token):
        """Checks whether `token` is a Wiki node (as opposed to a plain Drive folder). Returns (is_wiki, space_id)."""
        url = f"{LARK_BASE_URL}/open-apis/wiki/v2/spaces/get_node"
        headers = {"Authorization": f"Bearer {self.tenant_access_token}"}
        res = requests.get(url, headers=headers, params={"token": token}, timeout=15).json()
        if res.get("code") == 0:
            return True, res.get("data", {}).get("node", {}).get("space_id")
        return False, None

    def _convert_to_sheet(self, file_token, file_name, folder_token, poll_interval=2, max_attempts=15):
        """
        Converts an uploaded .xlsx (raw file_token) into a native Lark Sheet via the
        Import Task API, then deletes the raw upload. Returns (token, doc_type).

        The Import Task API can only mount directly into a plain Drive (cloud space)
        folder. If `folder_token` is actually a Wiki node, the Sheet is imported into
        the app's own Drive root instead, then moved into the Wiki via
        move_docs_to_wiki (Lark's documented path for this exact case).
        """
        is_wiki, space_id = self._resolve_wiki_space(folder_token)

        base_name = os.path.splitext(file_name)[0]
        import_payload = {
            "file_extension": "xlsx",
            "file_token": file_token,
            "type": "sheet",
            "file_name": base_name,
            # "point" is required by the API even though Lark's own docs call it optional.
            # Only plain cloud-space folders can be targeted directly; for a Wiki node,
            # mount_key="" imports into the app's Drive root, then we move it into the wiki below.
            "point": {"mount_type": 1, "mount_key": "" if is_wiki else folder_token}
        }

        sheet_token = self._run_import_task(import_payload, poll_interval, max_attempts)
        doc_type = "sheet"
        # The Drive delete API needs this obj_token. Moving into a Wiki wraps it in a
        # separate node_token used only for display/navigation - deleting BY node_token
        # 404s, since Drive and Wiki tokens live in different namespaces.
        delete_token = sheet_token
        display_token = sheet_token

        if is_wiki:
            if not space_id:
                raise RuntimeError("Resolved as a Wiki node but no space_id was returned")
            display_token = self._move_doc_to_wiki(space_id, folder_token, "sheet", sheet_token, poll_interval, max_attempts)
            doc_type = "wiki"

        print(f"[Lark] '{file_name}' converted to native Sheet! (Token: {display_token}, type: {doc_type})")
        self._delete_file(file_token, file_type="file")
        return display_token, doc_type, delete_token

    def _run_import_task(self, payload, poll_interval=2, max_attempts=15):
        """Creates a Drive Import Task and polls until it finishes. Returns the resulting document token."""
        url = f"{LARK_BASE_URL}/open-apis/drive/v1/import_tasks"
        headers = {
            "Authorization": f"Bearer {self.tenant_access_token}",
            "Content-Type": "application/json; charset=utf-8"
        }
        res = requests.post(url, headers=headers, json=payload, timeout=30).json()
        if res.get("code") != 0:
            raise RuntimeError(f"import_tasks create failed: {res.get('msg')} (code: {res.get('code')})")

        ticket = res["data"]["ticket"]
        status_url = f"{LARK_BASE_URL}/open-apis/drive/v1/import_tasks/{ticket}"
        status_headers = {"Authorization": f"Bearer {self.tenant_access_token}"}

        for _ in range(max_attempts):
            time.sleep(poll_interval)
            status_res = requests.get(status_url, headers=status_headers, timeout=15).json()
            if status_res.get("code") != 0:
                raise RuntimeError(f"import_tasks query failed: {status_res.get('msg')} (code: {status_res.get('code')})")

            result = status_res.get("data", {}).get("result", {})
            job_status = result.get("job_status")

            if job_status == 0:
                return result.get("token")

            if job_status not in (1, 2):
                raise RuntimeError(f"import job failed (status {job_status}): {result.get('job_error_msg')}")

        raise TimeoutError(f"import_tasks did not finish within {poll_interval * max_attempts}s")

    def _move_doc_to_wiki(self, space_id, parent_wiki_token, obj_type, obj_token, poll_interval=2, max_attempts=15):
        """Moves an existing Drive document into a Wiki space as a child of `parent_wiki_token`. Returns the wiki node token."""
        url = f"{LARK_BASE_URL}/open-apis/wiki/v2/spaces/{space_id}/nodes/move_docs_to_wiki"
        headers = {
            "Authorization": f"Bearer {self.tenant_access_token}",
            "Content-Type": "application/json; charset=utf-8"
        }
        payload = {"obj_type": obj_type, "obj_token": obj_token, "parent_wiki_token": parent_wiki_token}
        res = requests.post(url, headers=headers, json=payload, timeout=30).json()
        if res.get("code") != 0:
            raise RuntimeError(f"move_docs_to_wiki failed: {res.get('msg')} (code: {res.get('code')})")

        data = res.get("data", {})
        if data.get("wiki_token"):
            return data["wiki_token"]

        task_id = data.get("task_id")
        if not task_id:
            raise RuntimeError("move_docs_to_wiki returned neither wiki_token nor task_id")

        task_url = f"{LARK_BASE_URL}/open-apis/wiki/v2/tasks/{task_id}"
        task_headers = {"Authorization": f"Bearer {self.tenant_access_token}"}

        for _ in range(max_attempts):
            time.sleep(poll_interval)
            task_res = requests.get(task_url, headers=task_headers, params={"task_type": "move"}, timeout=15).json()
            if task_res.get("code") != 0:
                raise RuntimeError(f"wiki move task query failed: {task_res.get('msg')} (code: {task_res.get('code')})")

            for item in task_res.get("data", {}).get("task", {}).get("move_result", []):
                if item.get("obj_token") == obj_token:
                    status = item.get("status")
                    if status == 0:
                        return item.get("node_token")
                    if status == -1:
                        raise RuntimeError(f"wiki move failed: {item.get('status_msg')}")

        raise TimeoutError(f"move_docs_to_wiki task did not finish within {poll_interval * max_attempts}s")

    def _delete_file(self, file_token, file_type="file"):
        """Deletes a file from Lark Drive by token. Best-effort; failures are logged, not raised."""
        try:
            url = f"{LARK_BASE_URL}/open-apis/drive/v1/files/{file_token}?type={file_type}"
            headers = {"Authorization": f"Bearer {self.tenant_access_token}"}
            res = requests.delete(url, headers=headers, timeout=15).json()
            if res.get("code") != 0:
                print(f"[Lark] Warning: Failed to delete raw upload '{file_token}': {res.get('msg')}")
        except Exception as e:
            print(f"[Lark] Warning: Failed to delete raw upload '{file_token}': {e}")

    def _set_public_anyone_downloadable(self, file_token, file_type="file"):
        """
        Makes a Drive file open to anyone with the link, view + download, no
        Lark account required. Best-effort; failures are logged, not raised,
        since a permission-set failure shouldn't fail the whole upload.

        Three fields have to agree, verified against Lark's own official
        drive/v1/permissions/:token/public schema (larksuite/lark-openapi-mcp,
        gen-tools/zod/drive_v1.ts):
        - external_access=True: prerequisite for anyone outside this tenant to
          use the link at all - link_share_entity's "anyone_*" values are only
          honored when this is also true.
        - link_share_entity="anyone_readable": anyone with the link can view.
        - security_entity="anyone_can_view": this is specifically the
          copy/print/export/download toggle, extended to everyone who can view.
        """
        try:
            url = f"{LARK_BASE_URL}/open-apis/drive/v1/permissions/{file_token}/public"
            headers = {"Authorization": f"Bearer {self.tenant_access_token}"}
            payload = {
                "external_access": True,
                "link_share_entity": "anyone_readable",
                "security_entity": "anyone_can_view",
            }
            res = requests.patch(url, headers=headers, params={"type": file_type}, json=payload, timeout=15).json()
            if res.get("code") != 0:
                print(f"[Lark] Warning: Failed to set public/download permissions on '{file_token}': {res.get('msg')}")
            else:
                print(f"[Lark] '{file_token}' set to anyone-with-link, downloadable.")
        except Exception as e:
            print(f"[Lark] Warning: Failed to set public/download permissions on '{file_token}': {e}")

    def _upload_all(self, file_path, file_name, file_size, folder_token, parent_type="wiki"):
        url = f"{LARK_BASE_URL}/open-apis/drive/v1/files/upload_all"
        headers = {
            "Authorization": f"Bearer {self.tenant_access_token}"
        }
        
        with open(file_path, "rb") as f:
            files = {
                "file": (file_name, f, "application/octet-stream")
            }
            data = {
                "file_name": file_name,
                "parent_type": parent_type,
                "parent_node": folder_token,
                "size": str(file_size)
            }
            response = requests.post(url, headers=headers, files=files, data=data, timeout=120)

        res_json = response.json()
        if res_json.get("code") != 0:
            raise RuntimeError(f"[Lark] upload_all ({parent_type}) failed: {res_json.get('msg')} (code: {res_json.get('code')})")

        file_token = res_json.get("data", {}).get("file_token")
        print(f"[Lark] '{file_name}' uploaded successfully to {parent_type}! (File Token: {file_token})")
        return file_token

    def _upload_chunked(self, file_path, file_name, file_size, folder_token, parent_type="wiki"):
        prep_url = f"{LARK_BASE_URL}/open-apis/drive/v1/files/upload_prepare"
        headers = {
            "Authorization": f"Bearer {self.tenant_access_token}",
            "Content-Type": "application/json; charset=utf-8"
        }
        prep_payload = {
            "file_name": file_name,
            "parent_type": parent_type,
            "parent_node": folder_token,
            "size": file_size
        }
        prep_res = requests.post(prep_url, headers=headers, json=prep_payload, timeout=30).json()
        if prep_res.get("code") != 0:
            raise RuntimeError(f"[Lark] upload_prepare failed: {prep_res.get('msg')}")

        upload_id = prep_res["data"]["upload_id"]
        block_size = prep_res["data"]["block_size"]
        block_num = prep_res["data"]["block_num"]

        part_url = f"{LARK_BASE_URL}/open-apis/drive/v1/files/upload_part"
        with open(file_path, "rb") as f:
            for seq in range(block_num):
                chunk = f.read(block_size)
                part_headers = {"Authorization": f"Bearer {self.tenant_access_token}"}
                part_data = {
                    "upload_id": upload_id,
                    "seq": str(seq),
                    "size": str(len(chunk))
                }
                part_files = {
                    "file": (f"part_{seq}", chunk, "application/octet-stream")
                }
                part_res = requests.post(part_url, headers=part_headers, data=part_data, files=part_files, timeout=60).json()
                if part_res.get("code") != 0:
                    raise RuntimeError(f"[Lark] upload_part ({seq+1}/{block_num}) failed: {part_res.get('msg')}")
                print(f"[Lark] Uploaded part {seq+1}/{block_num}...")

        finish_url = f"{LARK_BASE_URL}/open-apis/drive/v1/files/upload_finish"
        finish_payload = {
            "upload_id": upload_id,
            "block_num": block_num
        }
        finish_res = requests.post(finish_url, headers=headers, json=finish_payload, timeout=30).json()
        if finish_res.get("code") != 0:
            raise RuntimeError(f"[Lark] upload_finish failed: {finish_res.get('msg')}")

        file_token = finish_res.get("data", {}).get("file_token")
        print(f"[Lark] Chunked upload completed for '{file_name}'! (File Token: {file_token})")
        return file_token

    def send_group_notification(
        self,
        chat_id=None,
        status="SUCCESS",
        shift_tab=None,
        excel_name=None,
        excel_token=None,
        excel_doc_type="file",
        excel_sheet_id=None,
        video_name=None,
        video_token=None,
        note=None
    ):
        target_chat = chat_id or self.chat_id

        if not target_chat and self.webhook_url:
            return self._send_webhook_notification(
                status=status,
                shift_tab=shift_tab,
                excel_name=excel_name,
                video_name=video_name,
                video_token=video_token,
                note=note
            )

        if not target_chat:
            raise ValueError("[Lark] Missing LARK_CHAT_ID in environment variables!")

        if not self.tenant_access_token:
            self.get_tenant_access_token()

        url = f"{LARK_BASE_URL}/open-apis/im/v1/messages?receive_id_type=chat_id"
        headers = {
            "Authorization": f"Bearer {self.tenant_access_token}",
            "Content-Type": "application/json; charset=utf-8"
        }

        header_color = "green" if status == "SUCCESS" else "red"
        status_title = f"PC/WEB Hourly Automation Completed ({shift_tab or get_current_shift_prefix()})" if status == "SUCCESS" else f"⚠️ Automation Failed ({shift_tab or get_current_shift_prefix()})"

        excel_path_segment = {"sheet": "sheets", "wiki": "wiki"}.get(excel_doc_type, "file")
        excel_url = f"https://{LARK_DOMAIN}/{excel_path_segment}/{excel_token}"
        if excel_sheet_id:
            excel_url += f"?sheet={excel_sheet_id}"
        video_link_text = f"[{video_name}](https://{LARK_DOMAIN}/file/{video_token})" if video_token else f"`{video_name or 'Uploaded to Video Folder'}`"
        excel_link_text = f"[{excel_name}]({excel_url})" if excel_token else f"`{excel_name or 'Updated'}`"

        action_msg = (
            "**Action Required:** Automation is done. Please proceed to test Manual EKYC.\n"

            "**Please take note and watch the video to make sure it matches the given result.**\n"
            "Download the video and upload it to the QA Drive.\n"
            "Check the result sheet and paste the result if it is accurate.\n"
        ) if status == "SUCCESS" else "**Action Required:** Automation encountered errors. Please check recording and Manual EKYC."

        elements = [
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": (
                        f"**Shift Slot:** `{shift_tab or get_current_shift_prefix()}`\n"
                        f"**Daily Test Sheet:** {excel_link_text}\n"
                        f"**Video Recording:** {video_link_text}\n\n"
                        f"{action_msg}"
                    )
                }
            }
        ]

        # Action Buttons (Video, Sheet) - EKYC is already a clickable link in the text above
        actions = []

        if video_token:
            actions.append({
                "tag": "button",
                "text": {
                    "tag": "plain_text",
                    "content": "Watch Video Recording"
                },
                "type": "default",
                "url": f"https://{LARK_DOMAIN}/file/{video_token}"
            })

        if excel_token:
            actions.append({
                "tag": "button",
                "text": {
                    "tag": "plain_text",
                    "content": "Open Hourly Sheet"
                },
                "type": "default",
                "url": excel_url
            })

        if actions:
            elements.append({
                "tag": "action",
                "actions": actions
            })

        if note:
            elements.append({
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": f"**Note:** {note}"
                }
            })

        card_content = {
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": status_title
                },
                "template": header_color
            },
            "elements": elements
        }

        payload = {
            "receive_id": target_chat,
            "msg_type": "interactive",
            "content": json.dumps(card_content)
        }

        response = requests.post(url, headers=headers, json=payload, timeout=15)
        res_json = response.json()

        if res_json.get("code") != 0:
            raise RuntimeError(f"[Lark] Failed to send chat message: {res_json.get('msg')} (code: {res_json.get('code')})")

        print(f"[Lark] Group chat notification sent successfully to {target_chat}!")

        message_id = res_json.get("data", {}).get("message_id")
        if message_id:
            self._buzz_message(message_id, target_chat)

        return res_json

    def _get_chat_member_ids(self, chat_id, id_type="open_id"):
        """
        Lists every human member of a chat (bot members are auto-filtered out by
        the API itself) and returns their IDs in `id_type`. Paginated - Lark caps
        each page, so this loops on page_token until the API stops returning one.
        """
        member_ids = []
        page_token = None
        headers = {"Authorization": f"Bearer {self.tenant_access_token}"}
        while True:
            params = {"member_id_type": id_type, "page_size": 100}
            if page_token:
                params["page_token"] = page_token
            url = f"{LARK_BASE_URL}/open-apis/im/v1/chats/{chat_id}/members"
            res = requests.get(url, headers=headers, params=params, timeout=15).json()
            if res.get("code") != 0:
                print(f"[Lark] Warning: Could not list chat members: {res.get('msg')}")
                break
            data = res.get("data", {})
            member_ids.extend(m.get("member_id") for m in data.get("items", []) if m.get("member_id"))
            page_token = data.get("page_token")
            if not data.get("has_more") or not page_token:
                break
        return member_ids

    def _buzz_message(self, message_id, chat_id):
        """
        Marks an already-sent message as urgent (Lark's "buzz") - pushes a
        notification to each member's app that bypasses Do Not Disturb. Unlike a
        normal chat post, this API has no "notify the whole chat" option; it only
        accepts an explicit list of individual user IDs, so every human member of
        the chat is looked up via _get_chat_member_ids() first. Best-effort:
        failures are logged, never raised, since a missed buzz shouldn't fail the
        whole notification.
        """
        try:
            member_ids = self._get_chat_member_ids(chat_id, id_type="open_id")
            if not member_ids:
                print("[Lark] Warning: No chat members found to buzz.")
                return
            url = f"{LARK_BASE_URL}/open-apis/im/v1/messages/{message_id}/urgent_app"
            headers = {"Authorization": f"Bearer {self.tenant_access_token}"}
            # PATCH, not POST - confirmed against the live API: POST returns a flat,
            # non-JSON 404 (no route registered), PATCH returns Lark's real response.
            res = requests.patch(
                url, headers=headers,
                params={"user_id_type": "open_id"},
                json={"user_id_list": member_ids},
                timeout=15
            ).json()
            if res.get("code") != 0:
                print(f"[Lark] Warning: Failed to buzz message '{message_id}': {res.get('msg')}")
            else:
                print(f"[Lark] Buzzed {len(member_ids)} chat member(s) for message '{message_id}'.")
        except Exception as e:
            print(f"[Lark] Warning: Failed to buzz message '{message_id}': {e}")

    def _send_webhook_notification(self, status="SUCCESS", shift_tab=None, excel_name=None, video_name=None, video_token=None, note=None):
        header_color = "green" if status == "SUCCESS" else "red"
        status_title = f"PC/WEB Hourly Automation Completed ({shift_tab or get_current_shift_prefix()})" if status == "SUCCESS" else f"⚠️ Automation Failed ({shift_tab or get_current_shift_prefix()})"
        video_link_text = f"[{video_name}](https://{LARK_DOMAIN}/file/{video_token})" if video_token else f"`{video_name or 'Uploaded to Video Folder'}`"
        action_msg = f"**Action Required:** Automation is done. Please proceed to test [**Manual EKYC**]({self.ekyc_url})."

        card_content = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {
                        "tag": "plain_text",
                        "content": status_title
                    },
                    "template": header_color
                },
                "elements": [
                    {
                        "tag": "div",
                        "text": {
                            "tag": "lark_md",
                            "content": (
                                f"**Shift Slot:** `{shift_tab or get_current_shift_prefix()}`\n"
                                f"**Daily Test Sheet:** `{excel_name or 'Updated'}`\n"
                                f"**Video Recording:** {video_link_text}\n\n"
                                f"{action_msg}"
                            )
                        }
                    },
                    {
                        "tag": "action",
                        "actions": [
                            {
                                "tag": "button",
                                "text": {
                                    "tag": "plain_text",
                                    "content": "📝 Proceed to Test EKYC"
                                },
                                "type": "primary",
                                "url": self.ekyc_url
                            }
                        ]
                    }
                ]
            }
        }

        resp = requests.post(self.webhook_url, json=card_content, timeout=15)
        print("[Lark] Webhook notification sent!")
        return resp.json()

    def process_automation_finish(self, video_path=None, start_time=None, end_time=None, status="SUCCESS", results_map=None, note=None):
        """
        Complete post-execution pipeline:
        1. Updates daily Excel report with PASS/FAIL results.
        2. Uploads video recording to LARK_RECORDINGS_FOLDER_TOKEN.
        3. Uploads daily Excel report to LARK_REPORT_FOLDER_TOKEN.
        4. Sends the completion alert to the Lark group chat.
        """
        # Step 1: Update Daily Excel Template
        try:
            excel_path, shift_tab = update_shift_results(
                start_time=start_time,
                end_time=end_time,
                video_attachment=video_path,
                status=status,
                results_map=results_map
            )
            excel_name = os.path.basename(excel_path)
        except Exception as e:
            print(f"[SheetUpdater] Error updating excel: {e}")
            excel_path, shift_tab, excel_name = None, None, None

        # Step 2: Upload Video to Dedicated Recordings Folder
        video_name = os.path.basename(video_path) if video_path else None
        video_token = None
        if video_path and os.path.exists(video_path) and self.video_folder_token:
            try:
                video_token, _, _ = self.upload_file_to_drive(video_path, folder_token=self.video_folder_token)
                if video_token:
                    self._set_public_anyone_downloadable(video_token)
            except Exception as e:
                print(f"[Lark] Warning: Video upload failed: {e}")
                note = f"Note: Video upload error ({e}). " + (note or "")

        # Step 3: Upload Daily Test Results Excel to Dedicated Reports Folder, converted to a native Sheet
        excel_token = None
        excel_doc_type = "file"
        excel_sheet_id = None
        if excel_path and os.path.exists(excel_path) and self.report_folder_token:
            try:
                excel_token, excel_doc_type, excel_delete_token = self._upload_daily_report(excel_path)
                if excel_delete_token and shift_tab:
                    excel_sheet_id = self._get_sheet_id_for_tab(excel_delete_token, shift_tab)
                if excel_delete_token:
                    # Same wiki-display-vs-underlying-token distinction _get_sheet_id_for_tab
                    # and _delete_file already rely on: the Permissions API is Drive-namespace,
                    # so it needs delete_token (the real sheet object), not excel_token (the
                    # wiki-mounted display token when doc_type == "wiki") - and always type
                    # "sheet" regardless of doc_type, matching _delete_file's own usage above.
                    self._set_public_anyone_downloadable(excel_delete_token, file_type="sheet")
            except Exception as e:
                print(f"[Lark] Warning: Excel report upload failed: {e}")

        # Step 4: Notify Group Chat with Direct Video, Sheet, and EKYC Link
        try:
            self.send_group_notification(
                status=status,
                shift_tab=shift_tab,
                excel_name=excel_name,
                excel_token=excel_token,
                excel_doc_type=excel_doc_type,
                excel_sheet_id=excel_sheet_id,
                video_name=video_name,
                video_token=video_token,
                note=note
            )
        except Exception as e:
            print(f"[Lark] Warning: Group chat notification failed: {e}")


if __name__ == "__main__":
    import sys
    video_file = sys.argv[1] if len(sys.argv) > 1 else None
    stat = sys.argv[2] if len(sys.argv) > 2 else "SUCCESS"
    # run.sh captures the real wall-clock start/end of the whole workflow (before
    # the recorder starts / after it stops) and passes them here - without this,
    # both START TIME and END TIME fall back to whatever moment lark_bot.py itself
    # happens to run, making them identical in the sheet.
    start_time_arg = sys.argv[3] if len(sys.argv) > 3 else None
    end_time_arg = sys.argv[4] if len(sys.argv) > 4 else None

    # script.py runs as a separate process and writes its real per-row results here,
    # since run.sh's own SUCCESS/FAIL only reflects whether that process crashed,
    # not which individual steps actually failed.
    results_map = None
    note = None
    results_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloaded_files", "last_run_results.json")
    if os.path.exists(results_file):
        try:
            with open(results_file, "r") as f:
                run_data = json.load(f)
            results_map = {int(k): v for k, v in run_data.get("results_map", {}).items()}
            error_details = run_data.get("error_details", [])
            if error_details:
                note = " | ".join(error_details)
            if run_data.get("status") == "FAIL":
                stat = "FAIL"
            os.remove(results_file)
        except Exception as e:
            print(f"[Lark] Warning: Could not read run results file: {e}")

    bot = LarkBot()
    bot.process_automation_finish(
        video_path=video_file,
        start_time=start_time_arg,
        end_time=end_time_arg,
        status=stat,
        results_map=results_map,
        note=note
    )
