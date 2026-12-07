import base64
import binascii
import io
import json
import logging
import mimetypes
from typing import Any

from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from ..auth.context import get_current_google_credentials

logger = logging.getLogger(__name__)


class DriveService:
    def __init__(self):
        pass

    @property
    def service(self):
        """Build a Drive service using the current user's credentials (per-request)."""
        creds = get_current_google_credentials()
        return build("drive", "v3", credentials=creds)

    def search_files(self, query: str, page_size: int = 10, shared_drive_id: str | None = None) -> list[dict]:
        page_size = max(1, min(page_size, 1000))
        params = {
            "q": query,
            "pageSize": page_size,
            "fields": "files(id, name, mimeType, modifiedTime, size, webViewLink, iconLink)",
            "supportsAllDrives": True,
            "includeItemsFromAllDrives": True,
        }
        if shared_drive_id:
            params["driveId"] = shared_drive_id
            params["corpora"] = "drive"
        else:
            params["corpora"] = "user"

        results = self.service.files().list(**params).execute()
        return results.get("files", [])

    def read_file_content(self, file_id: str) -> dict[str, Any]:
        meta = self.service.files().get(fileId=file_id, fields="mimeType, name").execute()
        mime_type = meta.get("mimeType")

        if mime_type.startswith("application/vnd.google-apps."):
            return self._export_google_file(file_id, mime_type)
        return self._download_regular_file(file_id, mime_type)

    def create_folder(self, folder_name: str, parent_folder_id: str | None = None, shared_drive_id: str | None = None) -> dict:
        metadata = {"name": folder_name.strip(), "mimeType": "application/vnd.google-apps.folder"}
        if parent_folder_id:
            metadata["parents"] = [parent_folder_id]
        elif shared_drive_id:
            metadata["parents"] = [shared_drive_id]

        return self.service.files().create(
            body=metadata,
            fields="id, name, parents, webViewLink, createdTime",
            supportsAllDrives=True,
        ).execute()

    def upload_file(self, filename: str, content_base64: str, parent_folder_id: str | None = None, shared_drive_id: str | None = None) -> dict:
        content_bytes = base64.b64decode(content_base64, validate=True)
        mime_type, _ = mimetypes.guess_type(filename)
        if mime_type is None:
            mime_type = "application/octet-stream"

        metadata = {"name": filename}
        if parent_folder_id:
            metadata["parents"] = [parent_folder_id]
        elif shared_drive_id:
            metadata["parents"] = [shared_drive_id]

        media = MediaIoBaseUpload(io.BytesIO(content_bytes), mimetype=mime_type)
        return self.service.files().create(
            body=metadata, media_body=media,
            fields="id,name,mimeType,modifiedTime,size,webViewLink",
            supportsAllDrives=True,
        ).execute()

    # Google typy, do kterych Drive umi nahrany obsah naimportovat (HTML/text/CSV/docx...).
    _IMPORTOVATELNE_GOOGLE_TYPY = {
        "application/vnd.google-apps.document",
        "application/vnd.google-apps.spreadsheet",
        "application/vnd.google-apps.presentation",
    }
    _LIMIT_JEDNODUCHEHO_UPLOADU = 5 * 1024 * 1024  # nad 5 MB chce Google resumable upload

    def update_file_content(
        self,
        file_id: str,
        content: str,
        content_mime_type: str = "text/html",
        encoding: str = "utf-8",
        allow_type_change: bool = False,
        expected_modified_time: str | None = None,
    ) -> dict:
        """Prepise obsah existujiciho souboru; ID souboru i odkaz zustavaji.

        U souboru Google (Docs, Sheets, Slides) Drive nahrany obsah prevede (HTML, text,
        CSV, docx...) a nahradi jim cely dokument. Predchozi obsah zustane v historii verzi
        dokumentu, takze jde vratit. Bez tohoto nastroje slo upravit jen metadata; kazda
        zmena obsahu znamenala novy soubor a novy odkaz.

        Pojistky (nalezy revize 15. 10. 2026): u jinych Google typu (slozka, zkratka,
        formular...) se nic neprepise; u obycejneho souboru (PDF, obrazek...) musi
        content_mime_type odpovidat typu souboru, jinak by vychozi text/html prepsal
        binarni soubor HTML - prepsani jinym typem jde jen s allow_type_change=True.
        expected_modified_time (RFC 3339 z files().get) chrani pred tichym prepsanim
        upravy, kterou mezitim udelal nekdo jiny.
        """
        if encoding == "base64":
            # MIME styl base64 ma odradkovani po 76 znacich; validate=True by ho odmitl.
            data = base64.b64decode("".join(content.split()), validate=True)
        elif encoding == "utf-8":
            data = content.encode("utf-8")
        else:
            raise ValueError(f"Nepodporovane encoding: {encoding!r} (povolene: 'utf-8', 'base64')")
        if not data:
            raise ValueError("Prazdny obsah: prepsat soubor prazdnym obsahem neni dovoleno")

        # supportsAllDrives i tady - bez nej vraci files().get na sdilene soubory 404.
        meta = self.service.files().get(
            fileId=file_id, fields="id, name, mimeType, modifiedTime, version", supportsAllDrives=True
        ).execute()
        typ = meta.get("mimeType") or ""
        nazev = meta.get("name")
        if typ.startswith("application/vnd.google-apps."):
            if typ not in self._IMPORTOVATELNE_GOOGLE_TYPY:
                return {
                    "error": True,
                    "message": f"'{nazev}' je {typ}, obsah lze prepsat jen u Google dokumentu, tabulky nebo prezentace",
                }
        elif content_mime_type != typ and not allow_type_change:
            return {
                "error": True,
                "message": f"'{nazev}' je {typ}, ale nahravany obsah je {content_mime_type}; "
                           "pro zmenu typu souboru zavolej znovu s allow_type_change=True",
            }
        if expected_modified_time and meta.get("modifiedTime") != expected_modified_time:
            return {
                "error": True,
                "message": f"'{nazev}' byl mezitim zmenen ({meta.get('modifiedTime')}, ocekavano {expected_modified_time}); "
                           "precti ho znovu a zapis zopakuj",
            }

        media = MediaIoBaseUpload(
            io.BytesIO(data), mimetype=content_mime_type,
            resumable=len(data) > self._LIMIT_JEDNODUCHEHO_UPLOADU,
        )
        vysledek = self.service.files().update(
            fileId=file_id,
            media_body=media,
            fields="id,name,mimeType,modifiedTime,version,webViewLink",
            supportsAllDrives=True,
        ).execute()
        vysledek["previous"] = {k: meta.get(k) for k in ("name", "mimeType", "modifiedTime", "version")}
        return vysledek

    # Duvody, se kterymi Drive odmitne presun souboru, ktery uzivateli nepatri nebo jehoz
    # rodice nevidi (parents vraci jen slozky, ke kterym ma volajici pristup).
    _DUVODY_BEZ_PRAVA_PRESUNOUT = frozenset({
        "cannotAddParent", "insufficientFilePermissions", "fileOwnerNotMemberOfWriterDomain",
    })

    @staticmethod
    def _duvody_chyby(e: HttpError) -> set[str]:
        """Duvody (reason) z chyby Drive API, napr. teamDrivesFolderMoveInNotSupported."""
        duvody = set()
        for d in getattr(e, "error_details", None) or []:
            if isinstance(d, dict) and d.get("reason"):
                duvody.add(d["reason"])
        try:
            telo = json.loads(e.content.decode("utf-8") if isinstance(e.content, bytes) else e.content or "{}")
            for d in (telo.get("error") or {}).get("errors") or []:
                if d.get("reason"):
                    duvody.add(d["reason"])
        except (ValueError, AttributeError, TypeError):
            pass
        return duvody

    def move_file(self, file_id: str, new_parent_id: str, remove_from_parent_id: str | None = None) -> dict:
        """Presune soubor nebo slozku do jine slozky (files().update s addParents/removeParents).

        Nic se nekopiruje: ID souboru i odkaz zustavaji, meni se rodic. S rodicem se ale
        prepocitaji zdedena opravneni: po presunu muze soubor (u slozky i cely jeji obsah)
        otevrit nekdo jiny nez predtim.

        Drive API v3 dovoli souboru jen jednoho rodice. Bez remove_from_parent_id se proto
        soubor odebere ze vsech soucasnych rodicu (bezny presun). remove_from_parent_id ma
        smysl jen u starsich souboru s vic rodici; kdyby po presunu zustal krome cile jeste
        jiny rodic, nastroj zapis odmitne. Soubor, ktery patri nekomu jinemu (prazdne parents
        neznamena, ze rodice nema - Drive vraci jen viditelne slozky), Drive presunout
        nedovoli; nastroj to rekne srozumitelne. Alias 'root' (Muj disk) se prelozi na skutecne ID.
        Slozku z Meho disku na sdileny disk Drive presunout nedovoli (vrati se srozumitelna chyba).
        """
        file_id = (file_id or "").strip()
        new_parent_id = (new_parent_id or "").strip()
        remove_from_parent_id = (remove_from_parent_id or "").strip() or None
        if not file_id or not new_parent_id:
            raise ValueError("file_id i new_parent_id jsou povinne")
        if file_id == "root":
            raise ValueError("Koren Meho disku ('root') nelze presunout")

        # 'root' je alias; v parents Drive vraci skutecne ID korene Meho disku.
        if "root" in (new_parent_id, remove_from_parent_id):
            koren = self.service.files().get(fileId="root", fields="id").execute()["id"]
            if new_parent_id == "root":
                new_parent_id = koren
            if remove_from_parent_id == "root":
                remove_from_parent_id = koren

        # supportsAllDrives - bez nej vraci files().get na sdilene soubory 404.
        meta = self.service.files().get(
            fileId=file_id, fields="id, name, mimeType, parents, webViewLink", supportsAllDrives=True
        ).execute()
        puvodni = list(meta.get("parents") or [])
        nazev = meta.get("name")
        # Az po prekladu aliasu root a s kanonickym ID souboru.
        if new_parent_id in (file_id, meta.get("id")):
            raise ValueError("Soubor nelze presunout sam do sebe")

        if remove_from_parent_id:
            if remove_from_parent_id not in puvodni:
                return {
                    "error": True,
                    "message": f"'{nazev}' neni ve slozce {remove_from_parent_id} (rodice: {', '.join(puvodni) or 'zadni'})",
                }
            odebrat = [remove_from_parent_id] if remove_from_parent_id != new_parent_id else []
        else:
            odebrat = [p for p in puvodni if p != new_parent_id]

        pridat = new_parent_id not in puvodni
        zbyde = [p for p in puvodni if p not in odebrat and p != new_parent_id]
        if zbyde:
            return {
                "error": True,
                "message": f"Drive dovoli souboru jen jednoho rodice; po presunu by '{nazev}' zustal i ve "
                           f"{', '.join(zbyde)}. Vynech remove_from_parent_id (odebere ze vsech slozek).",
            }

        if not pridat and not odebrat:
            # Uz je tam, kam ma byt; neni co menit.
            return {
                "id": meta.get("id", file_id), "name": nazev, "mimeType": meta.get("mimeType"),
                "parents": puvodni, "webViewLink": meta.get("webViewLink"),
                "previous_parents": puvodni, "changed": False,
            }

        params = {
            "fileId": file_id,
            "fields": "id, name, mimeType, parents, webViewLink",
            "supportsAllDrives": True,
        }
        if pridat:
            params["addParents"] = new_parent_id
        if odebrat:
            params["removeParents"] = ",".join(odebrat)

        try:
            vysledek = self.service.files().update(**params).execute()
        except HttpError as e:
            if "teamDrivesFolderMoveInNotSupported" in self._duvody_chyby(e):
                return {
                    "error": True,
                    "message": f"'{nazev}' je slozka a Drive nedovoli presunout slozku z Meho disku na sdileny disk. "
                               "Presun jednotlive soubory, nebo slozku na sdilenem disku zaloz a soubory do ni presun.",
                }
            duvody = self._duvody_chyby(e)
            if duvody & self._DUVODY_BEZ_PRAVA_PRESUNOUT:
                skryti = " Soucasnou slozku souboru nevidis." if not puvodni else ""
                return {
                    "error": True,
                    "message": f"'{nazev}' Drive presunout nedovolil ({', '.join(sorted(duvody))}).{skryti} "
                               "Soubor nejspis patri nekomu jinemu: presunout ho muze vlastnik, ty si do slozky "
                               "muzes dat zkratku.",
                }
            raise
        vysledek["previous_parents"] = puvodni
        vysledek["changed"] = True
        return vysledek

    def delete_file(self, file_id: str) -> dict:
        self.service.files().delete(fileId=file_id, supportsAllDrives=True).execute()
        return {"success": True}

    _COMMENT_FIELDS = "id, content, createdTime, resolved, author(displayName)"

    def create_comment(self, file_id: str, content: str, quoted_text: str | None = None) -> dict:
        """Prida komentar k souboru. Google u Docs nepripne komentar zalozeny pres API ke zvyraznenemu
        textu, proto citat (quoted_text) jde na zacatek textu komentare."""
        if not content or not content.strip():
            raise ValueError("Komentar nesmi byt prazdny.")
        text = content.strip()
        if quoted_text and quoted_text.strip():
            text = f"K textu: „{quoted_text.strip()}“\n\n{text}"
        return self.service.comments().create(
            fileId=file_id,
            body={"content": text},
            fields=self._COMMENT_FIELDS,
        ).execute()

    def list_comments(self, file_id: str, page_size: int = 100) -> list[dict]:
        result = self.service.comments().list(
            fileId=file_id,
            pageSize=min(max(1, page_size), 100),
            includeDeleted=False,
            fields=f"comments({self._COMMENT_FIELDS}, quotedFileContent(value), replies(content, author(displayName)))",
        ).execute()
        return result.get("comments", [])

    def list_shared_drives(self, page_size: int = 100) -> list[dict]:
        results = self.service.drives().list(
            pageSize=min(max(1, page_size), 100),
            fields="drives(id, name)",
        ).execute()
        return results.get("drives", [])

    def _export_google_file(self, file_id: str, mime_type: str) -> dict:
        export_map = {
            "application/vnd.google-apps.document": "text/markdown",
            "application/vnd.google-apps.spreadsheet": "text/csv",
            "application/vnd.google-apps.presentation": "text/plain",
            "application/vnd.google-apps.drawing": "image/png",
        }
        export_mime = export_map.get(mime_type)
        if not export_mime:
            return {"error": True, "message": f"Unsupported type: {mime_type}"}

        request = self.service.files().export_media(fileId=file_id, mimeType=export_mime)
        content = self._download(request)

        if export_mime.startswith("text/"):
            return {"mimeType": export_mime, "content": content.decode("utf-8"), "encoding": "utf-8"}
        return {"mimeType": export_mime, "content": base64.b64encode(content).decode(), "encoding": "base64"}

    def _download_regular_file(self, file_id: str, mime_type: str) -> dict:
        request = self.service.files().get_media(fileId=file_id, supportsAllDrives=True)
        content = self._download(request)

        if mime_type.startswith("text/") or mime_type == "application/json":
            return {"mimeType": mime_type, "content": content.decode("utf-8"), "encoding": "utf-8"}
        return {"mimeType": mime_type, "content": base64.b64encode(content).decode(), "encoding": "base64"}

    def _download(self, request) -> bytes:
        fh = io.BytesIO()
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return fh.getvalue()
