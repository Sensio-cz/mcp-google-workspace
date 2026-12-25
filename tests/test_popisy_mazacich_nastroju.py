"""Popisy mazacich nastroju rikaji, co se stane s daty (0.11.2).

Popis je jedine, co klient vidi pred zavolanim. Do 0.11.1 tu stalo jen "Smaz draft emailu.".
Tvrzeni jen podle dokumentace Googlu; co dokumentace nerika, musi byt v popisu priznane.
"""
import asyncio

import pytest

from mcp_google_workspace.server import mcp
from mcp_google_workspace.tools import calendar, gmail, sheets  # noqa: F401 - registrace nastroju


def _nastroj(nazev):
    (t,) = [t for t in asyncio.run(mcp.list_tools()) if t.name == nazev]
    return t


@pytest.mark.parametrize("nazev, fraze", [
    ("delete_gmail_draft", ["se smaze okamzite a natrvalo, mimo kos.", "Smazani nejde obnovit."]),
    ("sheets_delete_sheet", [
        "Smaze list vcetne vsech dat", "nema vlastni kos ani zpet.",
        "Dokumentace Googlu nepotvrzuje, ze se smazany list da vratit;",
        "starsi verzi celeho souboru, o smazanych listech se ale nezminuje."]),
    ("sheets_clear_range", [
        "Smaze vsechny hodnoty v rozsahu.", "vlastnosti bunek zustavaji.", "nema vlastni zpet.",
        "Dokumentace Googlu nepotvrzuje, ze se smazane hodnoty daji vratit;",
        "starsi verzi celeho souboru, o vymazanych bunkach se ale nezminuje."]),
    ("calendar_delete_event", [
        "Nepocitej s obnovou.", "Dokumentace Googlu nepotvrzuje, ze udalost smazana pres API,",
        "Kos popisuje jen napoveda aplikace Kalendar", "do kose nejde a obnovit ji nelze.",
        "(cela rada, nebo jeden vyskyt), dokumentace nerika."]),
])
def test_popis_varuje(nazev, fraze):
    popis = " ".join(_nastroj(nazev).description.split())
    varovani = popis.partition("POZOR:")[2]
    assert varovani, "chybi varovani"
    # Varovani musi byt na zacatku, ne az za popisem parametru.
    assert popis.index("POZOR:") < 80
    for f in fraze:
        assert f in varovani, f


@pytest.mark.parametrize("nazev, povinne, vsechny", [
    ("delete_gmail_draft", {"draft_id"}, {"draft_id"}),
    ("sheets_delete_sheet", {"spreadsheet_id", "sheet_id"}, {"spreadsheet_id", "sheet_id"}),
    ("sheets_clear_range", {"spreadsheet_id", "range_notation"}, {"spreadsheet_id", "range_notation"}),
    ("calendar_delete_event", {"calendar_id", "event_id"},
     {"calendar_id", "event_id", "send_updates", "fallback_calendars"}),
])
def test_vstup_nastroje_se_nezmenil(nazev, povinne, vsechny):
    schema = _nastroj(nazev).inputSchema
    assert set(schema["required"]) == povinne
    assert set(schema["properties"]) == vsechny
