"""drive_delete_file presouva do kose, nemaze natrvalo (0.11.1).

Do 0.11.0 volal nastroj files().delete, ktere kos obchazi, a popis o tom mlcel.
"""
import asyncio
import re
from unittest.mock import MagicMock, PropertyMock, patch

import httplib2
import pytest
from googleapiclient.errors import HttpError

from mcp_google_workspace.services.drive import DriveService

SLOZKA = "application/vnd.google-apps.folder"


def _service(chyba=None, koren="KOREN", **meta):
    soubor = {"id": "F1", "name": "Smlouva.pdf", "mimeType": "application/pdf", "parents": ["P1"],
              "explicitlyTrashed": False, "capabilities": {"canTrash": True}, **meta}
    svc = MagicMock()

    def get(**kw):
        m = MagicMock()
        # Jako Drive: jen pole, o ktera si kod rekl. Jinak by testy nepoznaly pojistku bez podkladu.
        pole = set(re.findall(r"\w+", kw["fields"]))
        zdroj = {"id": koren} if kw["fileId"] == "root" else soubor
        m.execute.return_value = {k: v for k, v in zdroj.items() if k in pole and v is not None}
        return m

    svc.files.return_value.get.side_effect = get
    zapis = svc.files.return_value.update.return_value.execute
    zapis.side_effect = chyba
    zapis.return_value = {"id": soubor["id"], "name": soubor["name"], "mimeType": soubor["mimeType"], "trashed": True}
    return svc


def _smaz(svc, file_id="F1"):
    with patch.object(DriveService, "service", new_callable=PropertyMock, return_value=svc):
        return DriveService().delete_file(file_id)


def _chyba(duvod, status=403):
    return HttpError(httplib2.Response({"status": status}),
                     b'{"error": {"message": "x", "errors": [{"reason": "%s"}]}}' % duvod.encode())


def test_soubor_jde_do_kose_a_nikdy_se_nemaze_natrvalo():
    svc = _service()
    v = _smaz(svc)
    svc.files().update.assert_called_once_with(
        fileId="F1", body={"trashed": True}, fields="id, name, mimeType, trashed", supportsAllDrives=True)
    assert not svc.files().delete.called
    assert not svc.files().emptyTrash.called
    assert svc.files().get.call_args.kwargs["supportsAllDrives"] is True
    assert v["success"] is True, "klienti ctou success i dnes"
    assert (v["id"], v["name"], v["trashed"], v["changed"]) == ("F1", "Smlouva.pdf", True, True)
    assert "v kosi" in v["message"]


def test_u_slozky_rekne_ze_jde_do_kose_i_obsah():
    assert "obsah" in _smaz(_service(mimeType=SLOZKA))["message"]
    assert "obsah" not in _smaz(_service())["message"]


def test_soubor_ktery_uz_v_kosi_je_se_znovu_nezapisuje():
    svc = _service(explicitlyTrashed=True)
    v = _smaz(svc)
    assert v["success"] is True and v["trashed"] is True and v["changed"] is False
    assert not svc.files().update.called


@pytest.mark.parametrize("meta,rada", [
    ({}, "vlastnik"),
    ({"driveId": "D1"}, "Spravce obsahu"),
])
def test_bez_prava_srozumitelna_chyba_a_zadny_zapis(meta, rada):
    svc = _service(capabilities={"canTrash": False}, **meta)
    v = _smaz(svc)
    assert v["error"] is True and v["success"] is False and (v["id"], v["name"]) == ("F1", "Smlouva.pdf")
    assert "Smlouva.pdf" in v["message"] and rada in v["message"]
    assert not svc.files().update.called and not svc.files().delete.called


@pytest.mark.parametrize("meta,rada", [({}, "vlastnik"), ({"driveId": "D1"}, "Spravce obsahu")])
def test_odmitnuti_az_pri_zapisu_je_stejna_chyba(meta, rada):
    v = _smaz(_service(chyba=_chyba("insufficientFilePermissions"), **meta))
    assert v["error"] is True and v["success"] is False and rada in v["message"]


def test_jina_chyba_googlu_se_nezamaskuje():
    with pytest.raises(HttpError):
        _smaz(_service(chyba=_chyba("rateLimitExceeded")))


@pytest.mark.parametrize("file_id,meta", [
    ("root", {}),
    ("KOREN", {"id": "KOREN", "mimeType": SLOZKA, "parents": None}),
    ("D1", {"id": "D1", "driveId": "D1", "mimeType": SLOZKA, "parents": None}),
    ("", {}), ("  ", {}),
])
def test_cely_disk_ani_prazdne_id_do_kose_neposle(file_id, meta):
    """Drive u korene Meho disku hlasi canTrash=True (zmereno 25. 12. 2026)."""
    svc = _service(**meta)
    with pytest.raises(ValueError):
        _smaz(svc, file_id)
    assert not svc.files().update.called


def test_cizi_slozka_bez_viditelneho_rodice_neni_koren():
    svc = _service(id="S1", mimeType=SLOZKA, parents=None)
    assert _smaz(svc, "S1")["success"] is True


def test_popis_nastroje_mluvi_o_kosi_a_vstup_zustal():
    from mcp_google_workspace.server import mcp
    from mcp_google_workspace.tools import drive  # noqa: F401
    (t,) = [t for t in asyncio.run(mcp.list_tools()) if t.name == "drive_delete_file"]
    assert "do kose" in t.description and "30 dn" in t.description and "obsah" in t.description
    assert t.inputSchema["required"] == ["file_id"] and set(t.inputSchema["properties"]) == {"file_id"}
