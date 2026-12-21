"""Cileny zapis do existujiciho Google dokumentu (0.10.0): docs_append_content, docs_insert_content.

Dosud slo dokument jen cely prepsat (drive_update_file_content). Falesna sluzba
(falesne_docs.py) zapis opravdu provede, kontroluje se vysledny dokument.
"""
import asyncio
from unittest.mock import PropertyMock, patch

import pytest

from mcp_google_workspace.auth.oauth_flow import SCOPES
from mcp_google_workspace.auth.token_store import GOOGLE_SCOPES
from mcp_google_workspace.services.docs import DocsService, u16

from .falesne_docs import OSOBA, FalesneDocs, Karta, Odst, Tab, Toc, http_chyba

DISK = "BULLET_DISC_CIRCLE_SQUARE"
CISLA = "NUMBERED_DECIMAL_ALPHA_ROMAN"
VLAJKA = "\U0001F1E8\U0001F1FF"  # 4 jednotky UTF-16
RODINA = "\U0001F468\u200D\U0001F469\u200D\U0001F467"  # emoji spojene ZWJ, 8 jednotek


def _jedna(*prvky):
    return FalesneDocs(Karta("t.0", "Karta 1", prvky))


def _volej(svc, metoda, *args, **kw):
    with patch.object(DocsService, "service", new_callable=PropertyMock, return_value=svc):
        return getattr(DocsService(), metoda)(*args, **kw)


def pridej(svc, content, content_format="markdown", tab_id=None):
    return _volej(svc, "append_content", "D1", content, content_format, tab_id)


def vloz(svc, kotva, content, position="after", **kw):
    return _volej(svc, "insert_content", "D1", kotva, content, position, **kw)


def texty(svc, i=0):
    return svc.karty[i].texty


def odst(svc, text):
    (o,) = [p for k in svc._vse() for p, *_ in k.odstavce() if p.text == text]
    return o


# -- append --------------------------------------------------------------------


def test_append_prida_na_konec_a_zbytek_nezmeni():
    svc = _jedna(Odst("Úvod", {"namedStyleType": "HEADING_1"}, heading_id="h.1"),
                 Odst("Poslední", {"alignment": "CENTER"}, text_styl={"bold": True}))
    v = pridej(svc, "## Dodatek\n\nText s **tučným** a [odkazem](https://sensio.cz).")

    assert texty(svc) == ["Úvod", "Poslední", "Dodatek", "Text s tučným a odkazem."]
    assert odst(svc, "Úvod").heading_id == "h.1"
    posledni = odst(svc, "Poslední")
    assert posledni.styl == {"namedStyleType": "NORMAL_TEXT", "alignment": "CENTER"}
    assert posledni.useky() == [("Poslední", {"bold": True})]
    assert odst(svc, "Dodatek").styl == {"namedStyleType": "HEADING_2"}
    novy = odst(svc, "Text s tučným a odkazem.")
    assert novy.styl == {"namedStyleType": "NORMAL_TEXT"}  # zarovnani na stred nezdedil
    assert novy.useky() == [
        ("Text s ", {}), ("tučným", {"bold": True}), (" a ", {}),
        ("odkazem", {"link": {"url": "https://sensio.cz"}}), (".", {}),
    ]
    assert v["written"] == {"paragraphs": 1, "headings": 1, "list_items": 0, "tables": 0, "links": 1,
                            "text_preview": "Dodatek\nText s tučným a odkazem."}
    assert v["webViewLink"] == "https://docs.google.com/document/d/D1/edit?tab=t.0"
    assert v["title"] == "Smlouva" and v["revision_id"] == svc.revize and "error" not in v
    assert svc.zapisy[0]["writeControl"] == {"requiredRevisionId": "r1"}


def test_append_vyuzije_prazdny_posledni_odstavec():
    svc = _jedna(Odst("A"), Odst(""))
    pridej(svc, "B")
    assert texty(svc) == ["A", "B"]


def test_append_za_posledni_nadpis_nebo_odrazku_je_nezmeni():
    odrazka = {"list": "l1", "preset": DISK, "uroven": 0}
    for styl, o in (({"namedStyleType": "HEADING_1"}, None), ({"indentStart": 36}, odrazka)):
        svc = _jedna(Odst("Konec", styl, o))
        pridej(svc, "Nový")
        puvodni, novy = svc.karty[0].prvky
        assert (puvodni.text, puvodni.odrazka) == ("Konec", o)
        assert puvodni.styl == {"namedStyleType": "NORMAL_TEXT", **styl}
        assert (novy.text, novy.odrazka, novy.styl) == ("Nový", None, {"namedStyleType": "NORMAL_TEXT"})


def test_prosty_text_se_zapise_doslova():
    svc = _jedna(Odst("A"))
    pridej(svc, "1. bod *x*\r\n\r\n    <b>y</b>\r7. z", content_format="text")
    assert texty(svc) == ["A", "1. bod *x*", "", "    <b>y</b>", "7. z"]
    assert all(p.odrazka is None and all(not s for _, s in p.useky()) for p in svc.karty[0].prvky)


# -- UTF-16 --------------------------------------------------------------------


def test_indexy_v_utf16_s_emoji_a_vlajkami():
    assert (u16("😀"), u16(VLAJKA), u16(RODINA)) == (2, 4, 8)
    svc = _jedna(Odst(f"Před {VLAJKA} 😀"), Odst(f"Kotva {RODINA}"), Odst("Za"))
    vloz(svc, f"Kotva {RODINA}", f"{VLAJKA} **tučně 😀** a [web {VLAJKA}](https://a.cz)\n\n- 😀 *x*\n  - {VLAJKA} **y**")

    assert texty(svc) == [f"Před {VLAJKA} 😀", f"Kotva {RODINA}", f"{VLAJKA} tučně 😀 a web {VLAJKA}",
                          "😀 x", f"{VLAJKA} y", "Za"]
    assert odst(svc, f"{VLAJKA} tučně 😀 a web {VLAJKA}").useky() == [
        (f"{VLAJKA} ", {}), ("tučně 😀", {"bold": True}), (" a ", {}),
        (f"web {VLAJKA}", {"link": {"url": "https://a.cz"}}),
    ]
    assert odst(svc, "😀 x").useky() == [("😀 ", {}), ("x", {"italic": True})]
    assert odst(svc, f"{VLAJKA} y").useky() == [(f"{VLAJKA} ", {}), ("y", {"bold": True})]


# -- insert --------------------------------------------------------------------


@pytest.mark.parametrize("position,cekano", [
    ("before", ["A", "N1", "N2", "Kotva v textu", "B"]), ("after", ["A", "Kotva v textu", "N1", "N2", "B"]),
])
def test_vlozeni_pred_a_za_odstavec_s_kotvou(position, cekano):
    svc = _jedna(Odst("A"), Odst("Kotva v textu", {"namedStyleType": "HEADING_2"}, heading_id="h.k"),
                 Odst("B", {"namedStyleType": "HEADING_3"}, heading_id="h.b"))
    v = vloz(svc, "v textu", "N1\n\nN2", position)
    assert "error" not in v and texty(svc) == cekano
    # Stavajici nadpisy si nechaji styl i ID, na ktere vedou odkazy a obsah.
    kotva, b = odst(svc, "Kotva v textu"), odst(svc, "B")
    assert (kotva.styl["namedStyleType"], kotva.heading_id) == ("HEADING_2", "h.k")
    assert (b.styl["namedStyleType"], b.heading_id) == ("HEADING_3", "h.b")
    assert odst(svc, "N1").styl == odst(svc, "N2").styl == {"namedStyleType": "NORMAL_TEXT"}


@pytest.mark.parametrize("dalsi", [Tab(1, 1), Toc("X")])
def test_za_kotvu_kdyz_nasleduje_tabulka_nebo_obsah(dalsi):
    svc = _jedna(Odst("Kotva", {"namedStyleType": "HEADING_1"}), dalsi, Odst("Z"))
    vloz(svc, "Kotva", "Nový")
    assert [p.text for p in svc.karty[0].prvky if isinstance(p, Odst)] == ["Kotva", "Nový", "Z"]
    assert svc.karty[0].prvky[2] is not None and not isinstance(svc.karty[0].prvky[2], Odst)
    assert odst(svc, "Kotva").styl["namedStyleType"] == "HEADING_1"
    assert odst(svc, "Nový").styl["namedStyleType"] == "NORMAL_TEXT"


def test_kotva_v_bunce_zustane_ve_sve_bunce():
    t = Tab(1, 2)
    t.bunky[0][0], t.bunky[0][1] = [Odst("Kotva")], [Odst("Vedle")]
    svc = _jedna(Odst("A"), t, Odst("Z"))
    vloz(svc, "Kotva", "- bod")
    assert texty(svc) == ["A", [["Kotva\nbod", "Vedle"]], "Z"]
    reset = [r["updateParagraphStyle"]["fields"] for r in svc.zapisy[0]["requests"] if "updateParagraphStyle" in r]
    assert not any("pageBreakBefore" in f for f in reset)  # v tabulce by Google vratil 400

    pred = len(svc.zapisy)
    v = vloz(svc, "Kotva", "| a |\n|---|\n| 1 |")
    assert v["error"] and "bunce tabulky" in v["message"] and len(svc.zapisy) == pred


def test_chybejici_kotva_nic_nezapise():
    svc = _jedna(Odst("A"))
    v = vloz(svc, "Neexistuje", "x")
    assert v["error"] and "neni" in v["message"] and svc.zapisy == []


def test_kotva_prerusena_zminkou_rekne_proc():
    svc = _jedna(Odst(f"Za firmu {OSOBA} podepise"), Odst("Z"))
    v = vloz(svc, "firmu podepise", "x")
    assert v["error"] and "preruseny" in v["message"] and svc.zapisy == []
    assert "zminka" in vloz(svc, "firmu Jan podepise", "x")["message"]
    vloz(svc, "podepise", "x")
    assert texty(svc) == [f"Za firmu {OSOBA} podepise", "x", "Z"]


def test_objekt_mimo_kotvu_se_neoznaci_za_pricinu():
    svc = _jedna(Odst(f"Cena  celkem {OSOBA}"))
    v = vloz(svc, "Cena celkem", "x")
    assert v["error"] and "preruseny" not in v["message"] and "presna shoda" in v["message"] and svc.zapisy == []


def test_vicenasobna_kotva_nic_nezapise():
    for prvky, pocet in ([(Odst("Cena"), Odst("Cena celkem")), 2], [(Odst("Cena a Cena"),), 2], [(Odst("aaa Cenaa"),), 0]):
        svc = _jedna(*prvky)
        v = vloz(svc, "Cena" if pocet else "aa", "x")
        assert v["error"] and svc.zapisy == [] and texty(svc) == [p.text for p in prvky]
        assert len(v["matches"]) == (pocet or 3)  # i prekryvne vyskyty


def test_kotva_nadpis_se_nepocita_podruhe_v_obsahu():
    svc = _jedna(Toc("Ceník"), Odst("Ceník", {"namedStyleType": "HEADING_1"}), Odst("Z"))
    assert "error" not in vloz(svc, "Ceník", "x")
    assert texty(svc) == ["TOC", "Ceník", "x", "Z"]


def test_kotva_snese_nezlomitelnou_mezeru():
    svc = _jedna(Odst("cena s\u00a0DPH"), Odst("Z"))
    vloz(svc, "s DPH", "x")
    assert texty(svc) == ["cena s\u00a0DPH", "x", "Z"]


def test_neplatne_parametry():
    svc = _jedna(Odst("A"))
    for volani in (lambda: vloz(svc, "A", "x", "vedle"), lambda: vloz(svc, " ", "x"), lambda: vloz(svc, "A\nB", "x"),
                   lambda: pridej(svc, "  \n"), lambda: pridej(svc, "x", content_format="html"),
                   lambda: _volej(svc, "append_content", " ", "x")):
        with pytest.raises(ValueError):
            volani()
    assert svc.zapisy == []


# -- karty ---------------------------------------------------------------------


def _s_kartami():
    return FalesneDocs(Karta("t.0", "První", [Odst("Stejné")], deti=[Karta("t.1", "Vnořená", [Odst("Jen tady")])]),
                       Karta("t.2", "Druhá", [Odst("Stejné")]))


def test_append_u_vic_karet_chce_vybrat_kartu():
    svc = _s_kartami()
    v = pridej(svc, "x")
    assert v["error"] and svc.zapisy == []
    assert v["tabs"] == [{"id": "t.0", "title": "První"}, {"id": "t.1", "title": "Vnořená"}, {"id": "t.2", "title": "Druhá"}]

    v = pridej(svc, "x\n\n| a |\n|---|\n| 1 |", tab_id="t.2")
    assert v["tab"] == {"id": "t.2", "title": "Druhá"} and v["webViewLink"].endswith("?tab=t.2")
    assert texty(svc, 1) == ["Stejné", "x", "", [["a"], ["1"]], ""]
    assert texty(svc, 0) == ["Stejné"]

    v = pridej(svc, "x", tab_id="t.9")
    assert v["error"] and len(v["tabs"]) == 3 and len(svc.zapisy) == 2


def test_kotva_se_hleda_ve_vsech_kartach():
    svc = _s_kartami()
    assert vloz(svc, "Stejné", "x")["error"] and svc.zapisy == []
    assert vloz(svc, "Jen tady", "x")["tab"]["id"] == "t.1"
    assert svc.karty[0].deti[0].texty == ["Jen tady", "x"]
    assert vloz(svc, "Stejné", "y", tab_id="t.2")["tab"]["id"] == "t.2"
    assert texty(svc, 1) == ["Stejné", "y"] and texty(svc, 0) == ["Stejné"]


# -- seznamy -------------------------------------------------------------------


def test_seznamy_urovne_a_text_za_nimi():
    svc = _jedna(Odst("A"))
    v = pridej(svc, "- a\n  - b\n    - c\n- d\n\n1. x\n2. **y**\n\nKonec")
    assert texty(svc) == ["A", "a", "b", "c", "d", "x", "y", "Konec"]
    assert [(p.odrazka or {}).get("preset") for p in svc.karty[0].prvky] == [None, DISK, DISK, DISK, DISK, CISLA, CISLA, None]
    assert [p.odrazka["uroven"] for p in svc.karty[0].prvky[1:7]] == [0, 1, 2, 0, 0, 0]
    assert odst(svc, "y").useky() == [("y", {"bold": True})]
    assert v["written"]["list_items"] == 6 and v["notes"] == []


def test_cislovany_seznam_nenavaze_na_predchozi():
    svc = _jedna(Odst("stary", odrazka={"list": "l1", "preset": CISLA, "uroven": 0}))
    v = pridej(svc, "1. novy")
    assert texty(svc) == ["stary", "", "novy"]
    assert odst(svc, "novy").odrazka["list"] != "l1" and odst(svc, "").odrazka is None
    assert any("prazdny odstavec" in n for n in v["notes"])
    # Odrazky naopak navazat smi, nic se tim nemeni.
    svc = _jedna(Odst("stary", odrazka={"list": "l1", "preset": DISK, "uroven": 0}))
    assert pridej(svc, "- novy")["notes"] == [] and odst(svc, "novy").odrazka["list"] == "l1"


def test_seznam_od_jineho_cisla_ma_cisla_v_textu():
    svc = _jedna(Odst("A"))
    v = pridej(svc, "7. sedm\n   - vnoreny\n8. osm")
    assert texty(svc) == ["A", "7. sedm", "- vnoreny", "8. osm"]
    assert all(p.odrazka is None for p in svc.karty[0].prvky)
    assert odst(svc, "- vnoreny").styl["indentStart"] == {"magnitude": 72, "unit": "PT"}
    assert any("od 1" in n for n in v["notes"])


def test_smiseny_seznam_drzi_cislovani_a_upozorni():
    svc = _jedna(Odst("A"))
    v = pridej(svc, "1. x\n   - detail\n2. y\n\n   druhy odstavec")
    assert texty(svc) == ["A", "x", "detail", "y\vdruhy odstavec"]
    assert len({p.odrazka["list"] for p in svc.karty[0].prvky[1:]}) == 1
    assert any("michal" in n for n in v["notes"])


# -- tabulky -------------------------------------------------------------------

TABULKA = f"| Jméno {VLAJKA} | Cena |\n|---|--:|\n| **Jan** 😀 | [web](https://a.cz) |\n| x |  |"


def test_tabulka_se_naplni_druhym_zapisem():
    svc = _jedna(Odst("A"), Tab(1, 1), Odst("Kotva"), Tab(3, 2), Odst("Z"))
    v = vloz(svc, "Kotva", f"- bod\n  - vnoreny\n\n{TABULKA}\n\nMezi\n\n| q |\n|---|\n| r |\n\n## Konec")
    assert "error" not in v and len(svc.zapisy) == 2 and v["revision_id"] == svc.revize
    plna = [[f"Jméno {VLAJKA}", "Cena"], ["Jan 😀", "web"], ["x", ""]]
    assert texty(svc) == ["A", [[""]], "Kotva", "bod", "vnoreny", "", plna, "", "Mezi", "", [["q"], ["r"]], "",
                          "Konec", [["", ""]] * 3, "Z"]
    t = svc.karty[0].prvky[6]
    assert t.bunky[0][0][0].useky() == [(f"Jméno {VLAJKA}", {"bold": True})]
    assert t.bunky[1][0][0].useky() == [("Jan", {"bold": True}), (" 😀", {})]
    assert t.bunky[1][1][0].useky() == [("web", {"link": {"url": "https://a.cz"}})]
    assert t.bunky[1][1][0].styl["alignment"] == "END"
    assert odst(svc, "Konec").styl["namedStyleType"] == "HEADING_2"
    assert v["written"]["tables"] == 2 and "[tabulka 3 x 2]" in v["written"]["text_preview"]


def test_jen_tabulka_do_prazdneho_dokumentu():
    svc = _jedna(Odst(""))
    pridej(svc, "| a |\n|---|\n| 1 |")
    assert texty(svc) == ["", [["a"], ["1"]], ""]


def test_cizi_zmena_mezi_zapisy_nenaplni_cizi_tabulku():
    svc = _jedna(Odst("A"), Odst("Kotva"), Odst("Z"), Tab(2, 1), Odst("konec"))

    def presun():  # cizi prazdna tabulka stejnych rozmeru se dostane pred nasi
        prvky = svc.karty[0].prvky
        i = max(i for i, p in enumerate(prvky) if isinstance(p, Tab))
        prvky.insert(1, prvky.pop(i))

    svc.po_zapisu[1] = lambda: svc.cizi_zmena(presun)
    v = vloz(svc, "Kotva", "| a |\n|---|\n| 1 |")
    assert v["error"] and v["partial"] and v["tables_state"] == "not_filled" and len(svc.zapisy) == 1
    assert "neopakuj" in v["message"] and v["webViewLink"]
    assert all(t == [[""], [""]] for t in texty(svc) if isinstance(t, list))


def test_druhy_zapis_odmitnuty_a_nejasny():
    svc = _jedna(Odst("A"))
    svc.pred_zapisem[2] = http_chyba(400, "Invalid requests")
    v = pridej(svc, "| a |\n|---|\n| 1 |")
    assert v["partial"] and v["tables_state"] == "not_filled"

    # Google tabulku naplnil, ale odpoved neprisla: nesmi se tvrdit, ze je prazdna.
    svc = _jedna(Odst("A"))
    svc.po_zapisu[2] = TimeoutError()
    v = pridej(svc, "| a |\n|---|\n| 1 |")
    assert v["partial"] and v["tables_state"] == "unknown" and len(svc.zapisy) == 2
    assert [["a"], ["1"]] in texty(svc)


@pytest.mark.parametrize("vstup,cast", [
    ("| a |\n|---|\n| 1 | 2 |", "vic bunek"),
    ("- x\n\n  | a |\n  |---|\n  | 1 |", "uvnitr seznamu"),
    ("> | a |\n> |---|\n> | 1 |", "uvnitr citace"),
    ("|" + "a|" * 21 + "\n|" + "-|" * 21, "moc velka"),
    ("- x\n\n  > c", "Citace uvnitr seznamu"),
])
def test_co_nejde_zapsat_skonci_chybou_pred_zapisem(vstup, cast):
    svc = _jedna(Odst("A"))
    with pytest.raises(ValueError, match=cast):
        pridej(svc, vstup)
    assert svc.zapisy == [] and svc.cteni == []


# -- nic se tise nezahodi ------------------------------------------------------


@pytest.mark.parametrize("znak", ["\x01", "\x0c", "\ue000"])
@pytest.mark.parametrize("vstup,fmt", [("a{}b", "text"), ("`a{}b`", "markdown"), ("| h |\n|---|\n| a{}b |", "markdown")])
def test_znaky_ktere_google_vyhazuje_se_odmitnou(znak, vstup, fmt):
    svc = _jedna(Odst("A"))
    with pytest.raises(ValueError, match=f"U\\+{ord(znak):04X}"):
        pridej(svc, vstup.format(znak), content_format=fmt)
    assert svc.zapisy == []


def test_nahradni_zapis_ma_upozorneni():
    svc = _jedna(Odst("A"))
    v = pridej(svc, "![logo](https://a.cz/l.png)\n\n---\n\n<div>html</div>\n\n[x](/relativni) <br> `kod` ~~pryc~~\n\n"
                    "```python\na = 1\nb = 2\n```\n\n> citace\n\n[ref]: https://b.cz\n\nřádek\njeden")
    assert texty(svc) == ["A", "logo", "---", "<div>html</div>", "x (/relativni) \v kod pryc", "a = 1\vb = 2",
                          "citace", "[ref]: https://b.cz", "řádek jeden"]
    assert odst(svc, "logo").useky()[0][1] == {"link": {"url": "https://a.cz/l.png"}}
    assert odst(svc, "citace").styl["indentStart"] == {"magnitude": 36, "unit": "PT"}
    assert ("kod", {"weightedFontFamily": {"fontFamily": "Courier New"}}) in odst(svc, "x (/relativni) \v kod pryc").useky()
    for cast in ("Obrazek", "caru", "HTML", "/relativni", "python"):
        assert any(cast in n for n in v["notes"]), cast


def test_hluboke_zanoreni_nic_neztrati():
    svc = _jedna(Odst("A"))
    v = pridej(svc, "\n".join("  " * i + f"- MARK{i}" for i in range(15)))
    assert texty(svc) == ["A"] + [f"MARK{i}" for i in range(15)]
    assert max(p.odrazka["uroven"] for p in svc.karty[0].prvky[1:]) == 8 and any("urovni" in n for n in v["notes"])

    svc = _jedna(Odst("A"))
    for vstup in ("\n".join("  " * i + f"- MARK{i}" for i in range(80)), "> " * 150 + "MARK"):
        with pytest.raises(ValueError, match="hluboko"):
            pridej(svc, vstup)
    assert svc.zapisy == []


def test_za_poslednim_nadpisem_upozorni_na_odkazy():
    # Kam pri rozdeleni odstavce prejde headingId, dokumentace nerika; tise to projit nesmi.
    svc = _jedna(Odst("Nadpis", {"namedStyleType": "HEADING_1"}, heading_id="h.1"))
    assert any("Nadpis" in n and "odkazy" in n for n in pridej(svc, "x")["notes"])
    svc = _jedna(Odst("Nadpis", {"namedStyleType": "HEADING_1"}, heading_id="h.1"), Odst("Z"))
    assert vloz(svc, "Nadpis", "x")["notes"] == [] and odst(svc, "Nadpis").heading_id == "h.1"


def test_cizi_text_v_nove_tabulce_se_nevydava_za_prazdnou():
    svc = _jedna(Odst("A"))

    def kolega():
        next(p for p in svc.karty[0].prvky if isinstance(p, Tab)).bunky[0][0] = [Odst("cizi")]

    svc.po_zapisu[1] = lambda: svc.cizi_zmena(kolega)
    v = pridej(svc, "| a |\n|---|\n| 1 |")
    assert v["tables_state"] == "not_filled" and "prazdn" not in v["message"] and "nekdo jiny" in v["message"]
    assert [["cizi"], [""]] in texty(svc)


def test_chybejici_revize_v_odpovedi_neni_cizi_zmena():
    svc = _jedna(Odst("A"))
    puvodni = svc._posli_odpoved
    svc._posli_odpoved = lambda *a: {k: x for k, x in puvodni(*a).items() if k != "writeControl"}
    v = pridej(svc, "| a |\n|---|\n| 1 |")
    assert v["tables_state"] == "not_filled" and "nevratil revizi" in v["message"] and len(svc.zapisy) == 1


# -- soubeh a chyby ------------------------------------------------------------


def test_soubezna_zmena_nic_nezapise():
    svc = _jedna(Odst("A"))
    svc.po_cteni[1] = lambda: svc.cizi_zmena(lambda: svc.karty[0].prvky.insert(0, Odst("cizi")))
    v = pridej(svc, "x")
    assert v["error"] and "nekdo zmenil" in v["message"] and "revision ID" in v["message"]
    assert texty(svc) == ["cizi", "A"] and len(svc.zapisy) == 1


def test_bez_prava_zapisu():
    svc = FalesneDocs(Karta("t.0", "K", [Odst("A")]), revize=None)
    assert "pravo" in pridej(svc, "x")["message"] and svc.zapisy == []


@pytest.mark.parametrize("chyba,cast,nejasne", [
    (http_chyba(403, "Google Docs API has not been used in project 123 before or it is disabled.", "SERVICE_DISABLED"),
     "docs.googleapis.com?project=123", False),
    (http_chyba(403), "pravo zapisu", False), (http_chyba(400, "Invalid"), "400", False),
    (http_chyba(503), "neni jiste", True), (TimeoutError(), "neni jiste", True),
])
def test_chyby_googlu_jsou_srozumitelne(chyba, cast, nejasne):
    svc = _jedna(Odst("A"))
    svc.pred_zapisem[1] = chyba
    v = pridej(svc, "x")
    assert v["error"] and cast in v["message"] and v.get("unknown", False) is nejasne
    assert ("Nic se nezapsalo" in v["message"]) is not nejasne


@pytest.mark.parametrize("chyba,cast", [
    (http_chyba(404), "neexistuje"), (http_chyba(403, "project 123", "SERVICE_DISABLED"), "zapnute Google Docs API"),
])
def test_chyba_uz_pri_cteni(chyba, cast):
    svc = _jedna(Odst("A"))

    def spadni():
        raise chyba

    svc.po_cteni[1] = spadni
    v = pridej(svc, "x")
    assert cast in v["message"] and "Nic se nezapsalo" in v["message"] and svc.zapisy == []


# -- registrace a opravneni ----------------------------------------------------


def test_nastroje_jsou_zaregistrovane_a_staci_stavajici_scope():
    from mcp_google_workspace import __main__  # noqa: F401
    from mcp_google_workspace.server import mcp

    nastroje = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert set(nastroje["docs_insert_content"].inputSchema["required"]) == {"document_id", "anchor_text", "content"}
    assert set(nastroje["docs_append_content"].inputSchema["required"]) == {"document_id", "content"}
    # Docs API u batchUpdate prijima i plny rozsah Drive, nove prihlaseni neni potreba.
    for rozsahy in (SCOPES, GOOGLE_SCOPES):
        assert "https://www.googleapis.com/auth/drive" in rozsahy
