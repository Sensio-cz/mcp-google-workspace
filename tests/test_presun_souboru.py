"""Presun souboru nebo slozky na Drive do jine slozky (0.7.0).

Konektor Google Drive na claude.ai odmita presunout soubor, ktery nezalozil sam
(rozsah opravneni). Sensio MCP ma plny scope `auth/drive`, takze presun zvladne:
`move_file` vola `files().update` s `addParents`/`removeParents` a
`supportsAllDrives=True`. Nic se nekopiruje, ID i odkaz zustavaji.
"""
from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from mcp_google_workspace.auth.oauth_flow import SCOPES
from mcp_google_workspace.auth.token_store import GOOGLE_SCOPES
from mcp_google_workspace.services.drive import DriveService


def _service(parents):
    svc = MagicMock()
    svc.files().get().execute.return_value = {
        "id": "F1", "name": "Smlouva.pdf", "mimeType": "application/pdf", "parents": parents,
    }
    svc.files().update().execute.return_value = {
        "id": "F1", "name": "Smlouva.pdf", "mimeType": "application/pdf", "parents": ["CIL"],
        "webViewLink": "https://drive.google.com/file/d/F1/view",
    }
    svc.files.reset_mock()
    return svc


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


def test_remove_from_parent_id_odebere_jen_tu_jednu_slozku():
    svc = _service(["A", "B"])
    _zavolej(svc, "F1", "CIL", remove_from_parent_id="B")

    (update,) = _volani(svc, "update")
    assert update.kwargs["addParents"] == "CIL"
    assert update.kwargs["removeParents"] == "B"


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
