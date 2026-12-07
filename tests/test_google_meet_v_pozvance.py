"""
Google Meet v pozvánce (calendar_create_event, calendar_patch_event).

PROČ TENHLE TEST EXISTUJE. Stuart zakládal pozvánky přes `calendar_create_event`
a Meet k nim přidat nešlo: služba neposílala `conferenceData` ani
`conferenceDataVersion=1`, takže lidé Meet doplňovali ručně (prosinec 2026).
Google bez `conferenceDataVersion=1` pole `conferenceData` tiše
zahodí, proto test hlídá obojí najednou.

Spuštění: uv run --with pytest --with cryptography pytest tests/test_google_meet_v_pozvance.py -q
"""

from unittest.mock import MagicMock, patch

from mcp_google_workspace.services import calendar as cal

MEET = "https://meet.google.com/abc-defg-hij"


def _api(odpoved: dict) -> MagicMock:
    api = MagicMock()
    api.events().insert().execute.return_value = odpoved
    api.events().patch().execute.return_value = odpoved
    api.events().insert.reset_mock()
    api.events().patch.reset_mock()
    return api


def _zalozit(api: MagicMock, **kw) -> tuple[dict, dict]:
    with patch.object(cal.CalendarService, "service", new=api):
        vysledek = cal.CalendarService().create_event(
            calendar_id="primary",
            summary="Schůzka",
            start_iso="2026-12-10T10:00:00+01:00",
            end_iso="2026-12-10T11:00:00+01:00",
            attendees=["host@example.com"],
            send_updates="all",
            **kw,
        )
    return vysledek, api.events().insert.call_args.kwargs


def test_bez_meetu_se_nic_nemeni():
    vysledek, volani = _zalozit(_api({"id": "e1", "htmlLink": "h"}))
    assert "conferenceData" not in volani["body"]
    assert "conferenceDataVersion" not in volani
    assert vysledek["ok"] is True
    assert "meet_link" not in vysledek


def test_s_meetem_posle_create_request_a_verzi():
    odpoved = {
        "id": "e1",
        "htmlLink": "h",
        "hangoutLink": MEET,
        "conferenceData": {"createRequest": {"status": {"statusCode": "success"}}},
    }
    vysledek, volani = _zalozit(_api(odpoved), add_google_meet=True)
    assert volani["conferenceDataVersion"] == 1
    zadost = volani["body"]["conferenceData"]["createRequest"]
    assert zadost["conferenceSolutionKey"] == {"type": "hangoutsMeet"}
    assert zadost["requestId"]
    assert volani["sendUpdates"] == "all"
    assert vysledek["meet_link"] == MEET
    assert vysledek["meet_status"] == "success"


def test_kazda_zadost_ma_jine_request_id():
    api = _api({"id": "e1"})
    _, prvni = _zalozit(api, add_google_meet=True)
    _, druhe = _zalozit(api, add_google_meet=True)
    id1 = prvni["body"]["conferenceData"]["createRequest"]["requestId"]
    id2 = druhe["body"]["conferenceData"]["createRequest"]["requestId"]
    assert id1 != id2


def test_pending_vrati_stav_bez_odkazu():
    odpoved = {"id": "e1", "conferenceData": {"createRequest": {"status": {"statusCode": "pending"}}}}
    vysledek, _ = _zalozit(_api(odpoved), add_google_meet=True)
    assert vysledek["meet_link"] is None
    assert vysledek["meet_status"] == "pending"


def test_odkaz_z_entry_points_kdyz_chybi_hangout_link():
    udalost = {
        "conferenceData": {
            "conferenceSolution": {"key": {"type": "hangoutsMeet"}},
            "entryPoints": [
                {"entryPointType": "phone", "uri": "tel:+420"},
                {"entryPointType": "video", "uri": MEET},
            ]
        }
    }
    assert cal.meet_link_from_event(udalost) == MEET
    assert cal.meet_link_from_event({}) is None


def test_odkaz_jine_sluzby_neni_meet():
    udalost = {
        "conferenceData": {
            "conferenceSolution": {"key": {"type": "addOn"}},
            "entryPoints": [{"entryPointType": "video", "uri": "https://zoom.example/j/1"}],
        }
    }
    assert cal.meet_link_from_event(udalost) is None


def _upravit(api: MagicMock, patches: dict, **kw) -> tuple[dict, dict]:
    with patch.object(cal.CalendarService, "service", new=api):
        vysledek = cal.CalendarService().patch_event(
            calendar_id="primary", event_id="e1", patches=patches, send_updates="all", **kw
        )
    return vysledek, api.events().patch.call_args.kwargs


def test_patch_prida_meet_k_existujici_udalosti():
    vysledek, volani = _upravit(_api({"id": "e1", "hangoutLink": MEET}), {}, add_google_meet=True)
    assert volani["conferenceDataVersion"] == 1
    assert volani["body"]["conferenceData"]["createRequest"]["conferenceSolutionKey"]["type"] == "hangoutsMeet"
    assert vysledek["meet_link"] == MEET
    assert vysledek["meet_status"] == "success"


def test_patch_nemeni_vstupni_slovnik():
    patches = {"summary": "Nový název"}
    _upravit(_api({"id": "e1"}), patches, add_google_meet=True)
    assert patches == {"summary": "Nový název"}


def test_patch_s_vlastnim_conference_data_posle_verzi():
    odpoved = {"id": "e1", "conferenceData": {"createRequest": {"status": {"statusCode": "success"}}}}
    vysledek, volani = _upravit(_api(odpoved), {"conferenceData": {"createRequest": {"requestId": "x"}}})
    assert volani["conferenceDataVersion"] == 1
    # cizi konference se nehlasi jako Google Meet
    assert "meet_status" not in vysledek
    assert "meet_link" not in vysledek


def test_patch_bez_meetu_neposila_verzi():
    vysledek, volani = _upravit(_api({"id": "e1"}), {"summary": "X"})
    assert "conferenceDataVersion" not in volani
    assert "meet_link" not in vysledek


def test_seznam_udalosti_ukaze_odkaz_na_meet():
    assert cal.normalize_event({"id": "e1", "hangoutLink": MEET}, "primary")["meet_link"] == MEET
    assert cal.normalize_event({"id": "e2"}, "primary")["meet_link"] is None


def test_patch_odmitne_meet_spolu_s_vlastnim_conference_data():
    api = _api({"id": "e1"})
    with patch.object(cal.CalendarService, "service", new=api):
        vysledek = cal.CalendarService().patch_event(
            calendar_id="primary", event_id="e1", patches={"conferenceData": {"entryPoints": []}},
            send_updates="all", add_google_meet=True,
        )
    assert vysledek["ok"] is False
    assert vysledek["error"] == "conflicting_conference_data"
    api.events().patch.assert_not_called()
