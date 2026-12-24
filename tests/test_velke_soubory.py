"""Nahrani velkeho souboru mimo parametr nastroje (0.11.0).

Nastroj zalozi na Disku relaci (resumable upload) a vrati jeji odkaz; obsah posle klient
sam PUTem. Chovani Googlu, na kterem to stoji, je zmerene 24. 12. 2026 (docs/velke-soubory.md).
"""
import asyncio
import http.client
import json
import logging
from unittest.mock import MagicMock, PropertyMock, patch

import httplib2
import pytest
from googleapiclient.errors import HttpError

from mcp_google_workspace.services import drive as modul
from mcp_google_workspace.services.drive import DriveService

DOC = "application/vnd.google-apps.document"
PDF = "application/pdf"
CAS = "2026-12-24T10:00:00.000Z"
TAJNE = "TAJNY-IDENTIFIKATOR"
ODKAZ = f"https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id={TAJNE}"


def _odpoved(status, telo=b"", **hlavicky):
    if isinstance(telo, dict):
        telo = json.dumps(telo).encode()
    return httplib2.Response({"status": status, **hlavicky}), telo


class Prostredi:
    """Sluzba Drive + dva HTTP klienti: prihlaseny (zalozeni relace) a anonymni (stav relace)."""

    def __init__(self, meta=None, zalozeni=None, stav=None, revize=None):
        self.svc = MagicMock()
        self.svc.files().get().execute.return_value = meta or {}
        if isinstance(revize, Exception):
            self.svc.revisions().list().execute.side_effect = revize
        else:
            self.svc.revisions().list().execute.return_value = {"revisions": [{"id": r} for r in revize or []]}
        self.prihlaseny = MagicMock()
        self.prihlaseny.request.return_value = zalozeni or _odpoved(200, location=ODKAZ)
        self.anonymni = MagicMock()
        self.anonymni.request.return_value = stav or _odpoved(308)

    def volej(self, metoda, *a, **k):
        with patch.object(DriveService, "service", new_callable=PropertyMock, return_value=self.svc), \
             patch.object(DriveService, "_http_uzivatele", return_value=self.prihlaseny), \
             patch.object(modul, "build_http", return_value=self.anonymni):
            return getattr(DriveService(), metoda)(*a, **k)

    @property
    def zadost(self):
        (c,) = self.prihlaseny.request.call_args_list
        return c.args[0], c.args[1], json.loads(c.kwargs["body"]), c.kwargs["headers"]


def _meta(typ=PDF, **k):
    return {"id": "F1", "name": "Smlouva.pdf", "mimeType": typ, "modifiedTime": CAS, "version": "6", "size": "10",
            "md5Checksum": "stare", "headRevisionId": "R1", "capabilities": {"canModifyContent": True}, **k}


# --- novy soubor ---------------------------------------------------------------------------

def test_novy_soubor_vrati_odkaz_svazany_s_nazvem_slozkou_velikosti_a_typem():
    p = Prostredi()
    v = p.volej("create_upload_link", "video.mp4", 4_000_000, parent_folder_id="P1")
    url, metoda, telo, hlavicky = p.zadost
    assert metoda == "POST" and url.startswith("https://www.googleapis.com/upload/drive/v3/files?")
    assert "uploadType=resumable" in url and "supportsAllDrives=true" in url
    assert telo == {"name": "video.mp4", "parents": ["P1"]}
    assert hlavicky["X-Upload-Content-Length"] == "4000000"
    assert hlavicky["X-Upload-Content-Type"] == "video/mp4"
    assert v["upload_url"] == ODKAZ and v["size_bytes"] == 4_000_000 and v["content_mime_type"] == "video/mp4"


def test_sdileny_disk_jako_rodic_a_neznamy_typ():
    p = Prostredi()
    v = p.volej("create_upload_link", "data.neznam", 5, shared_drive_id="D1")
    assert p.zadost[2]["parents"] == ["D1"]
    assert v["content_mime_type"] == "application/octet-stream"
    v = Prostredi().volej("create_upload_link", "zaloha.tar.gz", 5)
    assert v["content_mime_type"] == "application/octet-stream", "ne typ souboru uvnitr archivu"


@pytest.mark.parametrize("nazev,velikost,typ", [
    ("a.pdf", 0, None), ("a.pdf", -1, None), (" ", 5, None),
    ("a.pdf", 5, "pdf"), ("a.pdf", 5, "application/pdf\r\nX-Zlo: 1"), ("a.pdf", 5, DOC),
])
def test_spatny_vstup_skonci_pred_volanim_googlu(nazev, velikost, typ):
    p = Prostredi()
    with pytest.raises(ValueError):
        p.volej("create_upload_link", nazev, velikost, typ)
    assert not p.prihlaseny.request.called


def test_odmitnuti_googlem_je_chyba_a_nevraci_odkaz():
    p = Prostredi(zalozeni=_odpoved(403, {"error": {"message": "nemas pravo"}}))
    with pytest.raises(HttpError):
        p.volej("create_upload_link", "a.pdf", 5)


def test_odpoved_bez_odkazu_nebo_s_cizi_adresou_je_chyba():
    for z in (_odpoved(200), _odpoved(200, location="https://zlo.example/upload/drive/v3/files?upload_id=x")):
        with pytest.raises((RuntimeError, ValueError)):
            Prostredi(zalozeni=z).volej("create_upload_link", "a.pdf", 5)


# --- prepis --------------------------------------------------------------------------------

def test_prepis_jde_na_puvodni_id_bez_metadat_a_vrati_predchozi_stav():
    odkaz = ODKAZ.replace("/files?", "/files/F1?")
    p = Prostredi(meta=_meta(), zalozeni=_odpoved(200, location=odkaz), revize=["R0", "R1"])
    v = p.volej("create_update_link", "F1", 1_200_000, PDF, expected_modified_time=CAS)
    assert v["upload_url"] == odkaz and p.volej("check_upload", odkaz)["status"] == "waiting"
    url, metoda, telo, hlavicky = p.zadost
    assert metoda == "PATCH" and "/upload/drive/v3/files/F1?" in url and "supportsAllDrives=true" in url
    assert telo == {}, "nazev, slozka ani sdileni se pri prepisu nemeni"
    assert hlavicky["X-Upload-Content-Type"] == PDF
    assert v["previous"] == {"name": "Smlouva.pdf", "mimeType": PDF, "modifiedTime": CAS, "version": "6",
                             "size": "10", "md5Checksum": "stare", "headRevisionId": "R1", "revisionCount": 2}


@pytest.mark.parametrize("meta,typ,dalsi,v_hlasce", [
    (_meta("application/vnd.google-apps.folder"), PDF, {}, "vnd.google-apps.folder"),
    (_meta(), "text/html", {}, "allow_type_change"),
    (_meta(), PDF, {"expected_modified_time": "2026-01-01T00:00:00.000Z"}, "mezitim"),
    (_meta(capabilities={"canModifyContent": False}), PDF, {}, "nesmis"),
])
def test_pojistky_prepisu_odmitnou_drive_nez_vznikne_odkaz(meta, typ, dalsi, v_hlasce):
    p = Prostredi(meta=meta)
    v = p.volej("create_update_link", "F1", 5, typ, **dalsi)
    assert v["error"] is True and v_hlasce in v["message"]
    assert "upload_url" not in v and not p.prihlaseny.request.called


def test_zmena_typu_vyslovne_a_google_dokument():
    assert "upload_url" in Prostredi(meta=_meta()).volej("create_update_link", "F1", 5, "text/plain", True)
    assert "upload_url" in Prostredi(meta=_meta(DOC)).volej("create_update_link", "F1", 5, "text/html")


@pytest.mark.parametrize("fid", ["", "../about", "F1?x=1"])
def test_podivne_id_souboru_se_nedostane_do_adresy(fid):
    p = Prostredi(meta=_meta())
    with pytest.raises(ValueError):
        p.volej("create_update_link", fid, 5, PDF)
    assert not p.prihlaseny.request.called


# --- stav ----------------------------------------------------------------------------------

@pytest.mark.parametrize("odpoved,stav,prijato", [
    (_odpoved(308), "waiting", 0),
    (_odpoved(308, range="bytes=0-262143"), "in_progress", 262144),
    (_odpoved(404), "expired", None),
    (_odpoved(410), "expired", None),
    (_odpoved(499), "cancelled", None),
    (_odpoved(400, b"Invalid request."), "failed", None),
    (_odpoved(503), "unknown", None),
    (_odpoved(429), "unknown", None),
    (_odpoved(403), "unknown", None),
    (_odpoved(303, location="https://zlo.example/"), "unknown", None),
])
def test_stav_nedokoncene_relace(odpoved, stav, prijato):
    p = Prostredi(stav=odpoved)
    v = p.volej("check_upload", ODKAZ)
    assert v["status"] == stav and v.get("received_bytes") == prijato
    (c,) = p.anonymni.request.call_args_list
    assert c.args[1] == "PUT" and c.kwargs["headers"]["Content-Range"] == "bytes */*"
    assert TAJNE not in json.dumps(v), "odkaz se v odpovedi neopakuje"
    assert p.anonymni.follow_redirects is False
    assert odpoved[0].status == 308 or "cas z 'previous' prvniho odkazu" in v["message"]


def _hotovo(md5="abc", rev="R2"):
    return _odpoved(200, {"id": "F1", "md5Checksum": md5, "headRevisionId": rev})


def test_hotovo_vraci_velikost_a_md5_nactene_pod_uzivatelem():
    p = Prostredi(meta=_meta(size="77", md5Checksum="abc", headRevisionId="R2"), stav=_hotovo())
    v = p.volej("check_upload", ODKAZ, expected_md5=" ABC ")
    assert v["status"] == "complete" and v["md5_matches"] is True and v["changed_since_upload"] is False
    assert v["file"]["size"] == "77" and v["file"]["md5Checksum"] == "abc"
    kw = [c.kwargs for c in p.svc.files().get.call_args_list if c.kwargs][0]
    assert kw["fileId"] == "F1" and kw["supportsAllDrives"] is True
    assert Prostredi(meta=_meta(), stav=_hotovo()).volej("check_upload", ODKAZ, expected_md5="jine")["md5_matches"] is False
    assert Prostredi(meta=_meta(), stav=_hotovo()).volej("check_upload", ODKAZ)["md5_matches"] is None


def test_bez_prava_k_souboru_stav_nic_neprozradi():
    p = Prostredi(stav=_hotovo())
    p.svc.files().get().execute.side_effect = HttpError(httplib2.Response({"status": 404}), b"{}")
    with pytest.raises(HttpError):
        p.volej("check_upload", ODKAZ)


def test_zmena_az_po_nahrani_se_pozna():
    p = Prostredi(meta=_meta(headRevisionId="R3", md5Checksum="cizi"), stav=_hotovo())
    v = p.volej("check_upload", ODKAZ, expected_md5="abc")
    assert v["changed_since_upload"] is True
    assert v["md5_matches"] is True, "porovnava se to, co se nahralo, ne pozdejsi cizi verze"


@pytest.mark.parametrize("puvodne,ted,pozdeji,cekam", [
    (2, 3, False, False),
    (2, 4, False, True),
    (2, 4, True, False),       # nahrana + jedna pozdejsi
    (2, 5, True, None),        # treti verze muze byt z doby pred nahranim i po nem
    (2, 3, True, None),        # pozdejsi zmena musela verzi pridat, historie je promazana
    (5, 4, False, None),       # Drive mezitim promazal historii
    (98, 100, False, None),    # od 100 verzi Drive maze, pocet nevypovida
    (None, 3, False, None),
    (2, TimeoutError(), False, None),
    (2, http.client.IncompleteRead(b""), False, None),
    (2, httplib2.ServerNotFoundError(), False, None),
    (2, HttpError(httplib2.Response({"status": 403}), b"{}"), False, None),
])
def test_cizi_zmena_mezi_vydanim_odkazu_a_nahranim(puvodne, ted, pozdeji, cekam):
    revize = ted if isinstance(ted, Exception) else ["x"] * ted
    p = Prostredi(meta=_meta(headRevisionId="R9" if pozdeji else "R2"), stav=_hotovo(), revize=revize)
    v = p.volej("check_upload", ODKAZ, previous_revision_count=puvodne)
    assert v["overwrote_foreign_change"] is cekam


def test_verze_se_pocitaji_pred_nactenim_souboru():
    """Zmena mezi obema dotazy: u vydani odkazu se nesmi ztratit, u kontroly nesmi byt falesny poplach."""
    for metoda, args, k in (("create_update_link", ("F1", 5, PDF), {}),
                            ("check_upload", (ODKAZ,), {"previous_revision_count": 2})):
        p = Prostredi(meta=_meta(headRevisionId="R2"), stav=_hotovo(), revize=["R0", "R1", "R2"])
        poradi = []
        p.svc.revisions().list().execute.side_effect = lambda: poradi.append("verze") or {"revisions": [{"id": "x"}] * 3}
        meta = p.svc.files().get().execute.return_value
        p.svc.files().get().execute.side_effect = lambda meta=meta: poradi.append("soubor") or meta
        p.volej(metoda, *args, **k)
        assert poradi == ["verze", "soubor"], metoda


def test_pocet_verzi_u_google_dokumentu_a_bez_pristupu_k_historii_je_null():
    dok = _meta(DOC)
    del dok["headRevisionId"]
    v = Prostredi(meta=dok, revize=["a", "b"]).volej("create_update_link", "F1", 5, "text/html")
    assert v["upload_url"] and v["previous"]["revisionCount"] is None
    zakaz = HttpError(httplib2.Response({"status": 403}), b"{}")
    v = Prostredi(meta=_meta(), revize=zakaz).volej("create_update_link", "F1", 5, PDF)
    assert v["upload_url"] and v["previous"]["revisionCount"] is None


def test_novy_soubor_historii_necte():
    p = Prostredi(meta=_meta(headRevisionId="R2"), stav=_hotovo())
    p.svc.reset_mock()
    assert p.volej("check_upload", ODKAZ)["overwrote_foreign_change"] is None
    assert not p.svc.revisions.called


def test_google_dokument_bez_md5_a_revize_vraci_null():
    p = Prostredi(meta={"id": "F1", "mimeType": DOC}, stav=_odpoved(201, {"id": "F1"}))
    v = p.volej("check_upload", ODKAZ, expected_md5="abc", previous_revision_count=1)
    assert v["status"] == "complete"
    assert [v[k] for k in ("md5_matches", "changed_since_upload", "overwrote_foreign_change")] == [None] * 3


@pytest.mark.parametrize("chyba", [TimeoutError(), httplib2.ServerNotFoundError(), http.client.IncompleteRead(b"")])
def test_vypadek_spojeni_je_neznamy_stav_ne_vyjimka(chyba):
    p = Prostredi()
    p.anonymni.request.side_effect = chyba
    assert p.volej("check_upload", ODKAZ)["status"] == "unknown"


def test_relace_se_zaklada_pod_prihlasenym_uzivatelem_a_308_neni_presmerovani():
    udaje = object()
    with patch.object(modul, "get_current_google_credentials", return_value=udaje):
        http = DriveService()._http_uzivatele()
    assert http.credentials is udaje
    assert 308 not in http.http.redirect_codes


def test_historie_na_vic_strankach():
    p = Prostredi(meta=_meta(headRevisionId="R2"), stav=_hotovo())
    p.svc.revisions().list().execute.side_effect = [
        {"revisions": [{"id": "R1"}], "nextPageToken": "T"}, {"revisions": [{"id": "R2"}]}]
    assert p.volej("check_upload", ODKAZ, previous_revision_count=1)["overwrote_foreign_change"] is False
    assert p.svc.revisions().list.call_args.kwargs["pageToken"] == "T"


@pytest.mark.parametrize("url", [
    "", "http://www.googleapis.com/upload/drive/v3/files?upload_id=x",
    "https://zlo.example/upload/drive/v3/files?upload_id=x",
    "https://www.googleapis.com@zlo.example/upload/drive/v3/files?upload_id=x",
    "https://www.googleapis.com:8443/upload/drive/v3/files?upload_id=x",
    "https://www.googleapis.com/drive/v3/files?upload_id=x",
    "https://www.googleapis.com/upload/drive/v3/files/../../x?upload_id=x",
    "https://www.googleapis.com/upload/drive/v3/files",
    "https://www.googleapis.com/upload/drive/v3/files?upload_id=x\r\nX: 1",
])
def test_cizi_adresa_se_nevola_a_v_chybe_se_neopakuje(url):
    p = Prostredi()
    with pytest.raises(ValueError) as e:
        p.volej("check_upload", url)
    assert not p.anonymni.request.called
    assert not url or url not in str(e.value)


# --- tajemstvi a registrace ----------------------------------------------------------------

def test_odkaz_neni_v_logu(caplog):
    caplog.set_level(logging.DEBUG)
    p = Prostredi(meta=_meta(), stav=_hotovo())
    p.volej("create_upload_link", "a.pdf", 5)
    p.volej("check_upload", ODKAZ)
    Prostredi(stav=_odpoved(503)).volej("check_upload", ODKAZ)
    assert TAJNE not in caplog.text


def test_nastroje_jsou_zaregistrovane():
    from mcp_google_workspace.server import mcp
    from mcp_google_workspace.tools import drive  # noqa: F401
    nazvy = {t.name for t in asyncio.run(mcp.list_tools())}
    assert {"drive_create_upload_link", "drive_create_update_link", "drive_check_upload"} <= nazvy
