import base64
import binascii
import http.client
import io
import json
import logging
import mimetypes
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httplib2
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload, build_http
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

    def _duvod_neprepsat(
        self, meta: dict, content_mime_type: str, allow_type_change: bool, expected_modified_time: str | None
    ) -> dict | None:
        """Pojistky prepisu, spolecne pro prepis parametrem i odkazem. None = prepsat se smi."""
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
        return None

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
        chyba = self._duvod_neprepsat(meta, content_mime_type, allow_type_change, expected_modified_time)
        if chyba:
            return chyba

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

    # --- Velke soubory: obsah posila klient sam PUTem na odkaz relace --------------------
    #
    # Odkaz relace (resumable session URI) JE TAJEMSTVI: kdo ho ma, nahraje obsah bez dalsiho
    # prihlaseni. Nesmi do logu ani do textu chyby. Proto se tu nepouziva httpx - ten na urovni
    # INFO zapisuje celou adresu kazdeho pozadavku. Co Google u relace hlida a co ne, je zmerene
    # v docs/velke-soubory.md.
    _UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
    _CESTA_RELACE = re.compile(r"/upload/drive/v3/files(/[A-Za-z0-9_-]+)?")
    _POLE_SOUBORU = "id,name,mimeType,size,md5Checksum,modifiedTime,version,headRevisionId,webViewLink"

    # Bez teto rady by novy odkaz vzal za vychozi stav i cizi zmenu, ktera prisla mezitim.
    _RADA_NOVY_ODKAZ = "zaloz novy odkaz (u prepisu dej do expected_modified_time cas z 'previous' prvniho odkazu)."
    _CHYBY_SPOJENI = (OSError, httplib2.HttpLib2Error, http.client.HTTPException)
    # Drive drzi u bezneho souboru nejvys 100 verzi; pak pocet prestava vypovidat.
    _MAX_VERZI = 100

    def _http_uzivatele(self) -> AuthorizedHttp:
        """HTTP klient pod uctem prihlaseneho uzivatele (zalozeni relace)."""
        return AuthorizedHttp(get_current_google_credentials(), http=build_http())

    @staticmethod
    def _over_velikost_a_typ(size_bytes: int, content_mime_type: str) -> None:
        if size_bytes <= 0:
            raise ValueError("size_bytes musi byt presna velikost souboru v bajtech (vetsi nez 0)")
        if not re.fullmatch(r"[A-Za-z0-9.+_-]+/[A-Za-z0-9.+_-]+", content_mime_type):
            raise ValueError("content_mime_type musi byt ve tvaru typ/podtyp, napr. application/pdf")
        if content_mime_type.startswith("application/vnd.google-apps."):
            raise ValueError("content_mime_type je typ nahravaneho souboru, ne Google dokumentu")

    def _over_odkaz_relace(self, url: str) -> str:
        """Jen odkaz relace Drive na serveru Googlu; server nesmi jit pouzit k volani cizich adres."""
        chyba = ValueError("upload_url neni odkaz pro nahrani na Google Drive")
        if not url or not url.isascii() or not url.isprintable() or " " in url:
            raise chyba
        try:
            casti = urlsplit(url)
        except ValueError:
            raise chyba from None
        if (casti.scheme != "https" or casti.netloc != "www.googleapis.com"
                or not self._CESTA_RELACE.fullmatch(casti.path) or not parse_qs(casti.query).get("upload_id")):
            raise chyba
        return url

    def _zaloz_relaci(self, metoda: str, cesta: str, metadata: dict, size_bytes: int, content_mime_type: str) -> dict:
        dotaz = urlencode({"uploadType": "resumable", "supportsAllDrives": "true", "fields": self._POLE_SOUBORU})
        odpoved, telo = self._http_uzivatele().request(
            f"{self._UPLOAD_URL}{cesta}?{dotaz}", metoda, body=json.dumps(metadata),
            headers={
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": content_mime_type,
                "X-Upload-Content-Length": str(size_bytes),
            },
        )
        if odpoved.status != 200:
            raise HttpError(odpoved, telo)
        if not odpoved.get("location"):
            raise RuntimeError("Google nevratil odkaz pro nahrani")
        return {
            "upload_url": self._over_odkaz_relace(odpoved["location"]),
            "size_bytes": size_bytes,
            "content_mime_type": content_mime_type,
            "valid_for": "nejvys 7 dni, na jedno nahrani",
            "how_to": "curl -sS --fail-with-body -T SOUBOR \"$UPLOAD_URL\" (bez prihlaseni); pak drive_check_upload. "
                      "Nepouzity odkaz zrus: curl -sS -X DELETE \"$UPLOAD_URL\"",
        }

    def create_upload_link(
        self,
        filename: str,
        size_bytes: int,
        content_mime_type: str | None = None,
        parent_folder_id: str | None = None,
        shared_drive_id: str | None = None,
    ) -> dict:
        """Odkaz pro nahrani noveho souboru. Soubor vznikne az po nahrani celeho obsahu."""
        if not filename or not filename.strip():
            raise ValueError("filename je povinny")
        typ = content_mime_type
        if not typ:
            # U .tar.gz vraci Python typ vnitrniho souboru, proto se pri kompresi nepouzije.
            # octet-stream je bezpecna volba: Drive si typ odvodi z pripony (zmereno na docx).
            typ, komprese = mimetypes.guess_type(filename)
            if not typ or komprese:
                typ = "application/octet-stream"
        self._over_velikost_a_typ(size_bytes, typ)
        metadata: dict[str, Any] = {"name": filename}
        if parent_folder_id or shared_drive_id:
            metadata["parents"] = [parent_folder_id or shared_drive_id]
        return self._zaloz_relaci("POST", "", metadata, size_bytes, typ)

    def create_update_link(
        self,
        file_id: str,
        size_bytes: int,
        content_mime_type: str,
        allow_type_change: bool = False,
        expected_modified_time: str | None = None,
    ) -> dict:
        """Odkaz pro prepis obsahu existujiciho souboru; ID, odkaz, nazev i sdileni zustavaji.

        Pojistky jsou stejne jako u update_file_content, ale plati k okamziku vydani odkazu.
        Zmenu, kterou nekdo udela mezi vydanim a nahranim, Google neodmitne (zmereno); pozna ji
        az check_upload s previous_revision_count a puvodni obsah je v historii verzi.
        """
        if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id or ""):
            raise ValueError("file_id neni platne ID souboru")
        self._over_velikost_a_typ(size_bytes, content_mime_type)
        # Pred nactenim souboru: zmena mezi obema dotazy se pak ohlasi jako cizi, neztrati se.
        pocet_verzi = self._pocet_verzi(file_id)
        meta = self.service.files().get(
            fileId=file_id, fields=f"{self._POLE_SOUBORU},capabilities(canModifyContent)", supportsAllDrives=True
        ).execute()
        chyba = self._duvod_neprepsat(meta, content_mime_type, allow_type_change, expected_modified_time)
        if chyba:
            return chyba
        if not (meta.get("capabilities") or {}).get("canModifyContent"):
            return {"error": True, "message": f"Obsah souboru '{meta.get('name')}' nesmis menit (jen cteni nebo zamek)"}
        vysledek = self._zaloz_relaci("PATCH", f"/{file_id}", {}, size_bytes, content_mime_type)
        vysledek["previous"] = {
            k: meta.get(k)
            for k in ("name", "mimeType", "modifiedTime", "version", "size", "md5Checksum", "headRevisionId")
        }
        vysledek["previous"]["revisionCount"] = pocet_verzi if meta.get("headRevisionId") else None
        return vysledek

    def check_upload(
        self, upload_url: str, expected_md5: str | None = None, previous_revision_count: int | None = None
    ) -> dict:
        """Stav nahravani; po dokonceni velikost a MD5 souboru nactene pod prihlasenym uzivatelem."""
        url = self._over_odkaz_relace(upload_url)
        # Bez prihlaseni: odkaz staci a token uzivatele nema proc odchazet na adresu z parametru.
        klient = build_http()
        klient.follow_redirects = False
        neznamy = ("Google ted stav nevratil; zkus to za chvili znovu. Kdyz se to opakuje, stary odkaz zrus "
                   f"(curl -X DELETE) a {self._RADA_NOVY_ODKAZ}")
        try:
            odpoved, telo = klient.request(
                url, "PUT", body=b"", headers={"Content-Range": "bytes */*", "Content-Length": "0"}
            )
        except self._CHYBY_SPOJENI:
            return {"status": "unknown", "message": neznamy}
        if odpoved.status == 308:
            rozsah = re.fullmatch(r"bytes=0-(\d+)", odpoved.get("range") or "")
            prijato = int(rozsah.group(1)) + 1 if rozsah else 0
            return {"status": "in_progress" if prijato else "waiting", "received_bytes": prijato}
        if odpoved.status not in (200, 201):
            if odpoved.status in (404, 410):
                stav, zprava = "expired", f"Odkaz neplati nebo vyprsel; {self._RADA_NOVY_ODKAZ}"
            elif odpoved.status == 499:
                stav, zprava = "cancelled", f"Nahravani bylo zruseno; {self._RADA_NOVY_ODKAZ}"
            elif odpoved.status == 400:
                stav = "failed"
                zprava = f"Google nahravani odmitl (typicky jina velikost, nez byla ohlasena); {self._RADA_NOVY_ODKAZ}"
            else:
                stav, zprava = "unknown", neznamy
            return {"status": stav, "message": zprava, "http_status": odpoved.status}

        nahrano = json.loads(telo)
        # Google dokumenty nemaji md5Checksum ani headRevisionId, tam se porovnat neda (None).
        md5, revize = nahrano.get("md5Checksum"), nahrano.get("headRevisionId")
        # Verze se pocitaji pred nactenim souboru: uprava mezi obema dotazy se tak projevi jen jako
        # changed_since_upload, ne jako prepsana cizi zmena.
        zjistit_cizi = revize is not None and previous_revision_count is not None
        pocet_verzi = self._pocet_verzi(nahrano["id"]) if zjistit_cizi else None
        soubor = self.service.files().get(
            fileId=nahrano["id"], fields=f"{self._POLE_SOUBORU},trashed", supportsAllDrives=True
        ).execute()
        pozdeji_zmeneno = soubor.get("headRevisionId") != revize if revize else None
        return {
            "status": "complete",
            "file": soubor,
            "md5_matches": md5 == expected_md5.strip().lower() if expected_md5 and md5 else None,
            "changed_since_upload": pozdeji_zmeneno,
            "overwrote_foreign_change": self._prepsal_cizi_zmenu(
                previous_revision_count, pocet_verzi, bool(pozdeji_zmeneno)
            ),
        }

    def _pocet_verzi(self, file_id: str) -> int | None:
        """Kolik verzi soubor ma; None, kdyz historii nejde precist."""
        pocet, stranka = 0, None
        try:
            while True:
                r = self.service.revisions().list(
                    fileId=file_id, pageSize=1000, pageToken=stranka, fields="nextPageToken, revisions(id)"
                ).execute()
                pocet += len(r.get("revisions", []))
                stranka = r.get("nextPageToken")
                if not stranka:
                    return pocet
        except (HttpError, *self._CHYBY_SPOJENI):
            return None

    def _prepsal_cizi_zmenu(self, puvodni_pocet: int | None, pocet: int | None, pozdeji_zmeneno: bool) -> bool | None:
        """Pribyla od vydani odkazu krome nahrane verze jeste jina? None = neda se zjistit.

        Pocita se, neradi: cas verze si klient muze nastavit (synchronizace posila cas z disku)
        a cizi verze se starym casem by se v historii zaradila pred vychozi (zmereno 24. 12. 2026).
        Kazde nahrani, i stejneho obsahu, zalozi prave jednu verzi; prejmenovani zadnou.
        """
        if puvodni_pocet is None or pocet is None or pocet >= self._MAX_VERZI:
            return None
        # Odecte se nahrana verze a pripadne aspon jedna, ktera ji pozdeji nahradila.
        navic = pocet - puvodni_pocet - 1 - int(pozdeji_zmeneno)
        if navic == 0:
            return False
        # Zaporny rozdil = promazana historie; po pozdejsi zmene nejde rict, kdy dalsi verze vznikly.
        return None if navic < 0 or pozdeji_zmeneno else True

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
        """Presune soubor nebo slozku do kose (files().update s trashed=True).

        NIKDY files().delete: to kos obchazi a maze natrvalo. Do 0.11.0 to tak bylo a zkusebni
        soubor se tim ztratil bez moznosti obnovy. Trvale mazani server zamerne nenabizi.
        """
        file_id = (file_id or "").strip()
        if not file_id:
            raise ValueError("file_id je povinne")
        if file_id == "root":
            raise ValueError("Cely Muj disk ('root') do kose presunout nelze")
        meta = self.service.files().get(
            fileId=file_id,
            fields="id, name, mimeType, parents, driveId, explicitlyTrashed, capabilities(canTrash)",
            supportsAllDrives=True,
        ).execute()
        slozka = meta.get("mimeType") == "application/vnd.google-apps.folder"
        # Drive u korene Meho disku hlasi canTrash=True (zmereno 25. 12. 2026), proto vlastni pojistka.
        # Chybejici parents samo nestaci: nema je ani cizi slozka, jejihoz rodice uzivatel nevidi.
        if slozka and not meta.get("parents"):
            koren = self.service.files().get(fileId="root", fields="id").execute()["id"]
            if meta["id"] in (koren, meta.get("driveId")):
                raise ValueError("Cely disk do kose presunout nelze")

        zmenit = not meta.get("explicitlyTrashed")
        if zmenit:
            if not (meta.get("capabilities") or {}).get("canTrash"):
                return self._nesmi_do_kose(meta)
            try:
                meta |= self.service.files().update(
                    fileId=file_id, body={"trashed": True}, fields="id, name, mimeType, trashed", supportsAllDrives=True
                ).execute()
            except HttpError as e:
                if "insufficientFilePermissions" in self._duvody_chyby(e):
                    return self._nesmi_do_kose(meta)
                raise
        # Obsah slozky dorazi do kose se zpozdenim (zmereno: jednotky sekund).
        co = "Slozka je v kosi, jeji obsah se tam presune s ni (chvili to trva)." if slozka else "Soubor je v kosi."
        return {
            "success": True,
            "trashed": True,
            "changed": zmenit,
            "id": meta["id"],
            "name": meta.get("name"),
            "mimeType": meta.get("mimeType"),
            "message": f"{co} Obnovit jde v kosi Disku, Google ho po 30 dnech smaze natrvalo.",
        }

    @staticmethod
    def _nesmi_do_kose(meta: dict) -> dict:
        if meta.get("driveId"):
            kdo = "Na sdilenem disku to smi Spravce obsahu nebo Spravce disku."
        else:
            kdo = "V Mem disku to smi jen vlastnik souboru."
        return {
            "error": True,
            "success": False,
            "id": meta["id"],
            "name": meta.get("name"),
            "message": f"'{meta.get('name')}' do kose presunout nesmis, nic se nezmenilo. {kdo}",
        }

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
