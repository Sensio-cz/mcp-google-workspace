"""Presun souboru nebo slozky na Drive do jine slozky (0.7.0).

Konektor Google Drive na claude.ai odmita presunout soubor, ktery nezalozil sam
(rozsah opravneni). Sensio MCP ma plny scope `auth/drive`, takze presun zvladne:
`move_file` vola `files().update` s `addParents`/`removeParents` a
`supportsAllDrives=True`. Nic se nekopiruje, ID i odkaz zustavaji.
"""
import json
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from googleapiclient.errors import HttpError

from mcp_google_workspace.auth.oauth_flow import SCOPES
from mcp_google_workspace.auth.token_store import GOOGLE_SCOPES
from mcp_google_workspace.services.drive import DriveService


def _service(parents, koren="KOREN"):
    svc = MagicMock()
    soubor = {
        "id": "F1", "name": "Smlouva.pdf", "mimeType": "application/pdf", "parents": parents,
        "webViewLink": "https://drive.google.com/file/d/F1/view",
    }

    def _get(**kw):
        m = MagicMock()
        m.execute.return_value = {"id": koren} if kw.get("fileId") == "root" else soubor
        return m

    svc.files().get.side_effect = _get
    svc.files().update().execute.return_value = {
        "id": "F1", "name": "Smlouva.pdf", "mimeType": "application/pdf", "parents": ["CIL"],
        "webViewLink": "https://drive.google.com/file/d/F1/view",
    }
    svc.files.reset_mock()
    svc.files().get.side_effect = _get
    return svc


def _http_chyba(reason):
    resp = MagicMock(status=403, reason="Forbidden")
    telo = json.dumps({"error": {"code": 403, "errors": [{"reason": reason}]}}).encode()
    return HttpError(resp, telo)


def _volani(svc, metoda):
    return [c for c in getattr(svc.files(), metoda).call_args_list if c.kwargs]


def _zavolej(svc, *args, **kwargs):
    with patch.object(DriveService, "service", new_callable=PropertyMock, return_value=svc):
        return DriveService().move_file(*args, **kwargs)


def test_presun_odebere_ze_vsech_soucasnych_rodicu():
    svc = _service(["A", "B"])
    vysledek = _zavolej(svc, "F1", "CIL")

    (get,) = _volani(svc, "get")
    assert get.kwargs["supportsAllDrives"] is True
    assert "root" not in [c.kwargs.get("fileId") for c in _volani(svc, "get")]
    (update,) = _volani(svc, "update")
    kw = update.kwargs
    assert kw["fileId"] == "F1"
    assert kw["addParents"] == "CIL"
    assert kw["removeParents"] == "A,B"
    assert kw["supportsAllDrives"] is True
    assert "parents" in kw["fields"]
    assert "media_body" not in kw and "body" not in kw, "presun nema menit obsah ani metadata"
    assert vysledek["id"] == "F1"
    assert vysledek["name"] == "Smlouva.pdf"
    assert vysledek["parents"] == ["CIL"]
    assert vysledek["previous_parents"] == ["A", "B"]
    assert vysledek["changed"] is True


def test_presun_nekopiruje():
    svc = _service(["A"])
    _zavolej(svc, "F1", "CIL")
    assert not [c for c in svc.files().copy.call_args_list if c.kwargs]
    assert not [c for c in svc.files().create.call_args_list if c.kwargs]


def test_remove_from_parent_id_vymeni_jedineho_rodice():
    svc = _service(["A"])
    _zavolej(svc, "F1", "CIL", remove_from_parent_id="A")

    (update,) = _volani(svc, "update")
    assert update.kwargs["addParents"] == "CIL"
    assert update.kwargs["removeParents"] == "A"


def test_remove_from_parent_id_ktery_by_nechal_druheho_rodice_se_odmitne():
    # Drive API v3 dovoli jen jednoho rodice; pridat CIL a nechat A by Drive odmitl.
    svc = _service(["A", "B"])
    vysledek = _zavolej(svc, "F1", "CIL", remove_from_parent_id="B")

    assert vysledek["error"] is True
    assert "A" in vysledek["message"]
    assert not _volani(svc, "update")


def test_remove_from_parent_id_mimo_soucasne_rodice_je_chyba():
    svc = _service(["A"])
    vysledek = _zavolej(svc, "F1", "CIL", remove_from_parent_id="X")

    assert vysledek["error"] is True
    assert not _volani(svc, "update")


def test_cilova_slozka_mezi_rodici_se_neodebira():
    svc = _service(["A", "CIL"])
    _zavolej(svc, "F1", "CIL")

    (update,) = _volani(svc, "update")
    assert "addParents" not in update.kwargs
    assert update.kwargs["removeParents"] == "A"


def test_uz_je_v_cilove_slozce_nic_nemeni():
    svc = _service(["CIL"])
    vysledek = _zavolej(svc, "F1", "CIL")

    assert not _volani(svc, "update")
    assert vysledek["changed"] is False
    assert vysledek["parents"] == ["CIL"]
    assert vysledek["webViewLink"] == "https://drive.google.com/file/d/F1/view"


def test_root_jako_cil_se_prelozi_na_skutecne_id():
    svc = _service(["A"], koren="KOREN")
    _zavolej(svc, "F1", "root")

    (update,) = _volani(svc, "update")
    assert update.kwargs["addParents"] == "KOREN"
    assert update.kwargs["removeParents"] == "A"


def test_presun_z_korene_s_remove_root():
    svc = _service(["KOREN"], koren="KOREN")
    _zavolej(svc, "F1", "CIL", remove_from_parent_id="root")

    (update,) = _volani(svc, "update")
    assert update.kwargs["addParents"] == "CIL"
    assert update.kwargs["removeParents"] == "KOREN"


def test_root_kdyz_uz_je_v_koreni_nic_nemeni():
    svc = _service(["KOREN"], koren="KOREN")
    vysledek = _zavolej(svc, "F1", "root")

    assert not _volani(svc, "update")
    assert vysledek["changed"] is False


def test_slozka_na_sdileny_disk_vrati_srozumitelnou_chybu():
    svc = _service(["A"])
    svc.files().update().execute.side_effect = _http_chyba("teamDrivesFolderMoveInNotSupported")
    vysledek = _zavolej(svc, "F1", "SDILENY")

    assert vysledek["error"] is True
    assert "sdileny disk" in vysledek["message"]


def test_jina_chyba_api_se_nepolkne():
    svc = _service(["A"])
    svc.files().update().execute.side_effect = _http_chyba("insufficientFilePermissions")
    with pytest.raises(HttpError):
        _zavolej(svc, "F1", "CIL")


def test_soubor_bez_rodicu_jen_prida():
    # Soubor sdileny se mnou (bez rodice v mem Disku).
    svc = _service([])
    _zavolej(svc, "F1", "CIL")

    (update,) = _volani(svc, "update")
    assert update.kwargs["addParents"] == "CIL"
    assert "removeParents" not in update.kwargs


@pytest.mark.parametrize("file_id,cil", [("", "CIL"), ("F1", ""), ("  ", "CIL"), ("F1", "F1")])
def test_spatne_parametry_se_odmitnou_bez_volani_api(file_id, cil):
    svc = _service(["A"])
    with pytest.raises(ValueError):
        _zavolej(svc, file_id, cil)
    assert not _volani(svc, "get")
    assert not _volani(svc, "update")


def test_prihlaseni_zada_scope_drive_ktery_presun_dovoli():
    # drive.file by stacil jen na soubory zalozene timto serverem - presne to omezuje konektor claude.ai.
    assert "https://www.googleapis.com/auth/drive" in GOOGLE_SCOPES
    assert "https://www.googleapis.com/auth/drive" in SCOPES
