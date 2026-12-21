"""Cileny zapis do existujiciho Google dokumentu pres Docs API (documents.batchUpdate).

Na rozdil od drive_update_file_content se neprepisuje cely dokument: obsah se prida na
konec nebo k zadanemu textu a zbytek zustane, vcetne komentaru, navrhu a formatovani.
"""
import http.client
import logging
import re
from dataclasses import dataclass
from typing import Any

import httplib2
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from ..auth.context import get_current_google_credentials
from .docs_markdown import Kus, Obsah, Odstavec, Tabulka, preved

logger = logging.getLogger(__name__)

# Text se vklada do cizich odstavcu a dedi jejich vzhled, proto se vraci na vychozi.
_RESET_ODSTAVCE = (
    "namedStyleType,alignment,lineSpacing,spacingMode,spaceAbove,spaceBelow,"
    "indentFirstLine,indentStart,indentEnd,keepLinesTogether,keepWithNext,avoidWidowAndOrphan,"
    "borderBetween,borderTop,borderBottom,borderLeft,borderRight,shading"
)
_RESET_TEXTU = (
    "bold,italic,underline,strikethrough,smallCaps,backgroundColor,foregroundColor,"
    "fontSize,weightedFontFamily,baselineOffset,link"
)
_ODSAZENI_PT = 36
_NEJASNY_VYSLEDEK = (OSError, http.client.HTTPException, httplib2.HttpLib2Error)


def u16(text: str) -> int:
    """Delka v jednotkach UTF-16, ve kterych pocita Docs API (emoji = 2, vlajka = 4)."""
    return len(text.encode("utf-16-le")) // 2


class _Odmitnuto(Exception):
    """Nic se nezapsalo; text jde uzivateli jako chyba."""

    def __init__(self, zprava: str, **dalsi):
        super().__init__(zprava)
        self.dalsi = dalsi


@dataclass
class _Misto:
    """Kam se vklada. `zacatek` = index prvniho znaku noveho obsahu po vlozeni."""

    index: int
    pred: str
    za: str
    vzor: dict  # odstavec, jehoz styl vlozeny text zdedi
    predchozi: dict | None  # prvek tesne pred novym obsahem
    v_tabulce: bool = False

    @property
    def zacatek(self) -> int:
        return self.index + u16(self.pred)


# -- cteni dokumentu -----------------------------------------------------------


def _karty(tabs: list[dict]):
    for t in tabs or []:
        yield t
        yield from _karty(t.get("childTabs"))


def _popis_karty(karta: dict) -> dict:
    p = karta.get("tabProperties") or {}
    return {"id": p.get("tabId"), "title": p.get("title")}


def _telo(karta: dict) -> list[dict]:
    return ((karta.get("documentTab") or {}).get("body") or {}).get("content") or []


def _nadoby(content: list[dict], v_tabulce: bool = False):
    """Telo karty a obsah vsech bunek. Generovany obsah (tableOfContents) se vynechava:
    opakuje texty nadpisu a zapisovat do nej nejde."""
    yield content, v_tabulce
    for prvek in content:
        for radek in (prvek.get("table") or {}).get("tableRows") or []:
            for bunka in radek.get("tableCells") or []:
                yield from _nadoby(bunka.get("content") or [], True)


def _text_odstavce(prvek: dict) -> str:
    casti = []
    for e in prvek["paragraph"].get("elements") or []:
        if "textRun" in e:
            casti.append(e["textRun"].get("content") or "")
        else:  # obrazek, zminka, datum... - shoda pres ne vest nesmi
            casti.append("\ufffc")
    return "".join(casti).rstrip("\n")


def _sjednot_mezery(text: str) -> str:
    return text.replace("\u00a0", " ").replace("\u202f", " ")


def _pocet_vyskytu(text: str, hledany: str) -> int:
    pocet, i = 0, text.find(hledany)
    while i >= 0:
        pocet, i = pocet + 1, text.find(hledany, i + 1)  # i prekryvne
    return pocet


def _preruseno_objektem(text: str, hledany: str) -> bool:
    """Byl by hledany text v odstavci, kdyby v nem nebyl vlozeny objekt (zminka, datum...)?"""
    def bez_mezer_navic(t: str) -> str:
        return " ".join(t.split())

    hledany = bez_mezer_navic(hledany)
    # Kdyz text sedi i s objekty, lezi objekt mimo nej a neshodu zpusobily jen mezery.
    return hledany not in bez_mezer_navic(text) and hledany in bez_mezer_navic(text.replace("\ufffc", ""))


def _na_konec_odstavce(odstavec: dict, v_tabulce: bool) -> _Misto:
    # Vlozeny \n ukonci puvodni odstavec, novy obsah zacina az za nim (a jen ten se formatuje).
    return _Misto(odstavec["endIndex"] - 1, "\n", "", odstavec, odstavec, v_tabulce)


def _misto_na_konci(content: list[dict]) -> _Misto:
    posledni = content[-1] if content else {}
    if "paragraph" not in posledni:
        raise _Odmitnuto("Dokument nekonci odstavcem, konec se nepodarilo urcit. Nic se nezapsalo.")
    if posledni["endIndex"] - posledni.get("startIndex", 0) == 1:
        # Prazdny posledni odstavec se vyuzije.
        return _Misto(posledni.get("startIndex", 0), "", "", posledni, content[-2] if len(content) > 1 else None)
    return _na_konec_odstavce(posledni, False)


def _misto_u_kotvy(content: list[dict], i: int, position: str, v_tabulce: bool) -> _Misto:
    """Prednostne se vklada "text\\n" na zacatek odstavce: vsechny stavajici odstavce si tak
    nechaji svuj koncovy znak a s nim styl i headingId (odkazy na nadpis, obsah). Az kdyz za
    kotvou v teze nadobe zadny odstavec neni (konec, tabulka, obsah, zlom oddilu), vklada se
    pred koncovy znak odstavce s kotvou."""
    if position == "before":
        return _Misto(content[i]["startIndex"], "", "\n", content[i], content[i - 1] if i else None, v_tabulce)
    if i + 1 < len(content) and "paragraph" in content[i + 1]:
        return _Misto(content[i + 1]["startIndex"], "", "\n", content[i + 1], content[i], v_tabulce)
    return _na_konec_odstavce(content[i], v_tabulce)


# -- stavba pozadavku ----------------------------------------------------------


def _styl_kusu(k: Kus) -> tuple[dict, list[str]]:
    styl: dict[str, Any] = {}
    if k.bold:
        styl["bold"] = True
    if k.italic:
        styl["italic"] = True
    if k.strike:
        styl["strikethrough"] = True
    if k.code:
        styl["weightedFontFamily"] = {"fontFamily": "Courier New"}
    if k.link:
        styl["link"] = {"url": k.link}
    return styl, list(styl)


class _Pozadavky:
    def __init__(self, tab_id: str):
        self.tab_id = tab_id
        self.seznam: list[dict] = []

    def rozsah(self, od: int, do: int) -> dict:
        return {"startIndex": od, "endIndex": do, "tabId": self.tab_id}

    def misto(self, index: int) -> dict:
        return {"index": index, "tabId": self.tab_id}

    def pridej(self, typ: str, **telo) -> None:
        self.seznam.append({typ: telo})

    def styl_odstavce(self, od: int, do: int, styl: dict, pole: str) -> None:
        self.pridej("updateParagraphStyle", range=self.rozsah(od, do), paragraphStyle=styl, fields=pole)

    def styl_textu(self, od: int, kusy: list[Kus]) -> None:
        for k in kusy:
            do = od + u16(k.text)
            styl, pole = _styl_kusu(k)
            if pole and do > od:
                self.pridej("updateTextStyle", range=self.rozsah(od, do), textStyle=styl, fields=",".join(pole))
            od = do


def _pozadavky_textu(obsah: Obsah, misto: _Misto, tab_id: str) -> list[dict]:
    """Prvni zapis: text, styly, odrazky a prazdne tabulky.

    Kroky, ktere meni indexy (odrazky mazou uvodni tabulatory, tabulka vklada znaky),
    jdou az nakonec a odspodu nahoru, takze indexy vyssich mist zustavaji platne.
    """
    p = _Pozadavky(tab_id)
    texty = [b.text if isinstance(b, Odstavec) else "" for b in obsah.bloky]
    text = "\n".join(texty)
    if misto.pred + text + misto.za:  # samotna tabulka do prazdneho odstavce zadny text nema
        p.pridej("insertText", location=p.misto(misto.index), text=misto.pred + text + misto.za)

    zacatek = misto.zacatek
    konec = zacatek + u16(text) + 1  # vcetne koncoveho \n posledniho noveho odstavce
    if "bullet" in misto.vzor["paragraph"]:
        p.pridej("deleteParagraphBullets", range=p.rozsah(zacatek, konec))
    # pageBreakBefore uvnitr tabulky Docs API odmitne chybou 400.
    pole = _RESET_ODSTAVCE + ("" if misto.v_tabulce else ",pageBreakBefore")
    p.styl_odstavce(zacatek, konec, {"namedStyleType": "NORMAL_TEXT"}, pole)
    p.pridej("updateTextStyle", range=p.rozsah(zacatek, konec), textStyle={}, fields=_RESET_TEXTU)

    menici: list[tuple[str, dict]] = []
    otevreny_seznam = None
    od = zacatek
    for blok, t in zip(obsah.bloky, texty):
        do = od + u16(t) + 1
        if isinstance(blok, Tabulka):
            menici.append(("insertTable", {
                "location": p.misto(od), "rows": len(blok.radky), "columns": len(blok.radky[0]),
            }))
            otevreny_seznam = None
        else:
            if blok.nadpis:
                p.styl_odstavce(od, do, {"namedStyleType": f"HEADING_{blok.nadpis}"}, "namedStyleType")
            if blok.odsazeni:
                odsazeni = {"magnitude": _ODSAZENI_PT * blok.odsazeni, "unit": "PT"}
                p.styl_odstavce(od, do, {"indentStart": odsazeni, "indentFirstLine": odsazeni},
                                "indentStart,indentFirstLine")
            p.styl_textu(od + (blok.uroven if blok.seznam is not None else 0), blok.kusy)
            if blok.seznam is None:
                otevreny_seznam = None
            elif blok.seznam == otevreny_seznam:
                menici[-1][1]["range"]["endIndex"] = do
            else:
                menici.append(("createParagraphBullets", {
                    "range": p.rozsah(od, do),
                    "bulletPreset": "NUMBERED_DECIMAL_ALPHA_ROMAN" if blok.cislovany else "BULLET_DISC_CIRCLE_SQUARE",
                }))
                otevreny_seznam = blok.seznam
        od = do
    for typ, telo in reversed(menici):
        p.pridej(typ, **telo)
    return p.seznam


def _pozadavky_bunek(tabulky: list[Tabulka], prvky: list[dict], tab_id: str) -> list[dict]:
    """Druhy zapis: obsah bunek, odspodu nahoru. Kazda bunka musi byt prazdna."""
    p = _Pozadavky(tab_id)
    for tabulka, prvek in reversed(list(zip(tabulky, prvky))):
        radky = prvek["table"].get("tableRows") or []
        if [len(r.get("tableCells") or []) for r in radky] != [len(r) for r in tabulka.radky]:
            raise _Odmitnuto("zalozena tabulka ma jine rozmery, nez se cekalo")
        for radek, r in reversed(list(zip(tabulka.radky, radky))):
            for sloupec, (kusy, bunka) in reversed(list(enumerate(zip(radek, r["tableCells"])))):
                content = bunka.get("content") or []
                if len(content) != 1 or "paragraph" not in content[0] or _text_odstavce(content[0]):
                    raise _Odmitnuto("zalozena tabulka uz neni prazdna")
                if not kusy:
                    continue
                od = content[0]["startIndex"]
                text = "".join(k.text for k in kusy)
                p.pridej("insertText", location=p.misto(od), text=text)
                p.styl_textu(od, kusy)
                if tabulka.zarovnani[sloupec]:
                    p.styl_odstavce(od, od + u16(text), {"alignment": tabulka.zarovnani[sloupec]}, "alignment")
    return p.seznam


# -- chyby Googlu --------------------------------------------------------------


def _zprava_chyby(e: HttpError) -> str:
    telo = e.content.decode("utf-8", "replace") if isinstance(e.content, bytes) else str(e.content or "")
    status = int(e.resp.status)
    if status == 403 and ("SERVICE_DISABLED" in telo or "accessNotConfigured" in telo):
        projekt = re.search(r"project[= ]+(\d+)", telo)
        return (
            "V Google Cloud projektu, pod kterym se server prihlasuje, neni zapnute Google Docs API. Zapne ho spravce: "
            "https://console.cloud.google.com/apis/library/docs.googleapis.com"
            + (f"?project={projekt.group(1)}" if projekt else "")
        )
    if status == 403:
        return "K dokumentu nemas pravo zapisu (nebo prihlaseni nema rozsah pro Google Disk)."
    if status == 404:
        return "Dokument s timhle ID neexistuje, nebo k nemu nemas pristup."
    if status == 429:
        return "Google hlasi prilis mnoho pozadavku, zkus to za chvili."
    return f"Google Docs API vratilo chybu {status}: {getattr(e, 'reason', '') or 'bez popisu'}"


def _je_nejasna(e: Exception) -> bool:
    """Mohl se zapis provest, i kdyz odpoved neprisla? 4xx je jiste odmitnuti."""
    return not isinstance(e, HttpError) or int(e.resp.status) >= 500


class DocsService:
    @property
    def service(self):
        """Build a Docs service using the current user's credentials (per-request)."""
        creds = get_current_google_credentials()
        return build("docs", "v1", credentials=creds)

    def append_content(self, document_id: str, content: str, content_format: str = "markdown",
                       tab_id: str | None = None) -> dict:
        """Prida obsah na konec dokumentu (nebo karty tab_id); zbytek nemeni."""
        obsah = preved(content, content_format)

        def najdi(karty: list[dict]) -> tuple[dict, _Misto]:
            if len(karty) > 1:
                raise _Odmitnuto(
                    "Dokument ma vic karet; rekni pres tab_id, na konec ktere se ma psat. Nic se nezapsalo.",
                    tabs=[_popis_karty(k) for k in karty],
                )
            return karty[0], _misto_na_konci(_telo(karty[0]))

        return self._zapis(document_id, obsah, tab_id, najdi)

    def insert_content(self, document_id: str, anchor_text: str, content: str, position: str = "after",
                       content_format: str = "markdown", tab_id: str | None = None) -> dict:
        """Vlozi obsah jako samostatne odstavce pred/za odstavec, ve kterem je anchor_text."""
        if position not in ("before", "after"):
            raise ValueError(f"Nepodporovana position: {position!r} (povolene: 'before', 'after')")
        kotva = _sjednot_mezery((anchor_text or "").strip())
        if not kotva:
            raise ValueError("anchor_text nesmi byt prazdny")
        if "\n" in kotva or "\r" in kotva:
            raise ValueError("anchor_text musi byt z jednoho odstavce (bez zalomeni radku)")
        obsah = preved(content, content_format)

        def najdi(karty: list[dict]) -> tuple[dict, _Misto]:
            nalezy, pres_objekt = [], False
            for karta in karty:
                for nadoba, v_tabulce in _nadoby(_telo(karta)):
                    for i, prvek in enumerate(nadoba):
                        if "paragraph" not in prvek:
                            continue
                        text = _sjednot_mezery(_text_odstavce(prvek))
                        pres_objekt = pres_objekt or _preruseno_objektem(text, kotva)
                        nalezy += [(karta, nadoba, i, v_tabulce, text)] * _pocet_vyskytu(text, kotva)
            if not nalezy and pres_objekt:
                raise _Odmitnuto(
                    f"Text '{kotva}' je v dokumentu preruseny vlozenym objektem (obrazek, zminka cloveka, datum, odkaz "
                    "na soubor...), nic se nezapsalo. Zadej jen souvisly text pred nim nebo za nim."
                )
            if not nalezy:
                raise _Odmitnuto(
                    f"Text '{kotva}' v dokumentu neni, nic se nezapsalo. Hleda se presna shoda (i velikost pismen) "
                    "uvnitr jednoho odstavce, bez znacek markdownu a bez vlozenych objektu (zminka cloveka, datum, "
                    "odkaz na soubor, obrazek); zahlavi, zapati, poznamky pod carou a generovany obsah se neprohledavaji."
                )
            if len(nalezy) > 1:
                raise _Odmitnuto(
                    f"Text '{kotva}' je v dokumentu {len(nalezy)}x, nic se nezapsalo. Zadej delsi text, "
                    "ktery je tam jen jednou, nebo kartu pres tab_id.",
                    matches=[{"tab": _popis_karty(k), "paragraph": t[:200]} for k, _, _, _, t in nalezy[:10]],
                )
            karta, nadoba, i, v_tabulce, _ = nalezy[0]
            if v_tabulce and any(isinstance(b, Tabulka) for b in obsah.bloky):
                raise _Odmitnuto("Text je v bunce tabulky a tabulku do bunky tenhle nastroj nevklada. Nic se nezapsalo.")
            return karta, _misto_u_kotvy(nadoba, i, position, v_tabulce)

        return self._zapis(document_id, obsah, tab_id, najdi)

    # -- zapis -----------------------------------------------------------------

    @staticmethod
    def _nacti(svc, document_id: str) -> dict:
        # Indexy pouzitelne pro zapis dava jen SUGGESTIONS_INLINE (navrhy v textu zabiraji misto).
        return svc.documents().get(
            documentId=document_id, includeTabsContent=True, suggestionsViewMode="SUGGESTIONS_INLINE",
        ).execute()

    @staticmethod
    def _posli(svc, document_id: str, pozadavky: list[dict], revize: str) -> dict:
        # requiredRevisionId, ne targetRevisionId: indexy i jedinecnost kotvy plati jen pro
        # prectenou verzi. Target by zapis sloucil s cizi zmenou a obsah mohl skoncit jinde.
        return svc.documents().batchUpdate(documentId=document_id, body={
            "requests": pozadavky, "writeControl": {"requiredRevisionId": revize},
        }).execute()

    def _zapis(self, document_id: str, obsah: Obsah, tab_id: str | None, najdi) -> dict:
        document_id = (document_id or "").strip()
        if not document_id:
            raise ValueError("document_id je povinne")
        svc = self.service
        try:
            dokument = self._nacti(svc, document_id)
        except HttpError as e:
            return {"error": True, "message": f"{_zprava_chyby(e)} Nic se nezapsalo."}

        try:
            revize = dokument.get("revisionId")
            if not revize:
                raise _Odmitnuto("K dokumentu nemas pravo zapisu (Google nevratil revisionId). Nic se nezapsalo.")
            vsechny = list(_karty(dokument.get("tabs")))
            karty = [k for k in vsechny if not tab_id or _popis_karty(k)["id"] == tab_id]
            if not karty:
                raise _Odmitnuto(f"Karta {tab_id} v dokumentu neni. Nic se nezapsalo.",
                                 tabs=[_popis_karty(k) for k in vsechny])
            karta, misto = najdi(karty)
        except _Odmitnuto as e:
            return {"error": True, "message": str(e), "title": dokument.get("title"), **e.dalsi}

        self._oddel_cislovany_seznam(obsah, misto)
        if misto.pred and misto.vzor["paragraph"].get("paragraphStyle", {}).get("headingId"):
            # Rozdeleni odstavce: dokumentace nerika, ktera cast si necha headingId.
            obsah.poznamka(
                f"Obsah se vlozil hned za nadpis '{_text_odstavce(misto.vzor)[:80]}', za kterym uz zadny odstavec nebyl. "
                "Over, ze odkazy na tento nadpis (i z obsahu dokumentu) porad vedou na nej."
            )
        popis = _popis_karty(karta)
        tabulky = [b for b in obsah.bloky if isinstance(b, Tabulka)]
        try:
            odpoved = self._posli(svc, document_id, _pozadavky_textu(obsah, misto, popis["id"]), revize)
        except (HttpError, *_NEJASNY_VYSLEDEK) as e:
            return self._chyba_zapisu(svc, document_id, revize, e)
        nova_revize = (odpoved.get("writeControl") or {}).get("requiredRevisionId")

        vysledek = {
            "id": document_id,
            "title": dokument.get("title"),
            "tab": popis,
            "webViewLink": f"https://docs.google.com/document/d/{document_id}/edit?tab={popis['id']}",
            "written": self._co_se_zapsalo(obsah),
            "notes": obsah.poznamky,
        }
        if tabulky:
            pred = sum(1 for x in _telo(karta) if "table" in x and x["startIndex"] < misto.index)
            celkem = sum(1 for x in _telo(karta) if "table" in x) + len(tabulky)
            potiz, nova_revize = self._napln_tabulky(
                svc, document_id, popis["id"], tabulky, pred, celkem, nova_revize)
            if potiz:
                return {**vysledek, "error": True, "partial": True, **potiz}
        vysledek["revision_id"] = nova_revize
        return vysledek

    def _napln_tabulky(self, svc, document_id: str, tab_id: str, tabulky: list[Tabulka],
                       pred: int, celkem: int, revize: str | None) -> tuple[dict | None, str | None]:
        """Druhy zapis. Google nedovoli tabulku zalozit a naplnit v jednom batchUpdate.

        Plni se jen tehdy, kdyz je dokument presne v revizi z prvniho zapisu. Po cizi zmene
        uz poradi tabulek nedokazuje, ktera je nase, a obsah by mohl skoncit v cizi tabulce.
        """
        def nenaplneno(duvod: str) -> dict:
            return {"tables_state": "not_filled", "message": (
                f"Text je zapsany, ale tabulky ({len(tabulky)}) tenhle nastroj nenaplnil: {duvod}. "
                "Cele volani neopakuj, text by byl v dokumentu dvakrat. Precti dokument, nez s tabulkami neco "
                "udelas: mohl do nich mezitim psat nekdo jiny."
            )}

        try:
            dokument = self._nacti(svc, document_id)
            if not revize:
                return nenaplneno("Google po prvnim zapisu nevratil revizi dokumentu"), None
            if dokument.get("revisionId") != revize:
                return nenaplneno("dokument mezitim nekdo zmenil"), None
            karta = next((k for k in _karty(dokument.get("tabs")) if _popis_karty(k)["id"] == tab_id), {})
            prvky = [x for x in _telo(karta) if "table" in x]
            if len(prvky) != celkem:
                return nenaplneno("v dokumentu je jiny pocet tabulek, nez se cekalo"), None
            pozadavky = _pozadavky_bunek(tabulky, prvky[pred:pred + len(tabulky)], tab_id)
        except _Odmitnuto as e:
            return nenaplneno(str(e)), None
        except HttpError as e:
            return nenaplneno(_zprava_chyby(e)), None
        except _NEJASNY_VYSLEDEK as e:
            return nenaplneno(f"dokument se nepodarilo znovu precist ({type(e).__name__})"), None

        if not pozadavky:
            return None, revize
        try:
            odpoved = self._posli(svc, document_id, pozadavky, revize)
        except (HttpError, *_NEJASNY_VYSLEDEK) as e:
            if not _je_nejasna(e):
                return nenaplneno(_zprava_chyby(e)), None
            logger.warning("Naplneni tabulek: nejasny vysledek (%s)", type(e).__name__)
            return {"tables_state": "unknown", "message": (
                "Text je zapsany, ale na naplneni tabulek Google neodpovedel: mohou byt plne i prazdne. "
                "Podivej se do dokumentu a cele volani neopakuj, text by v nem byl dvakrat."
            )}, None
        return None, (odpoved.get("writeControl") or {}).get("requiredRevisionId")

    def _chyba_zapisu(self, svc, document_id: str, revize: str, e: Exception) -> dict:
        if _je_nejasna(e):
            logger.warning("Zapis do dokumentu: nejasny vysledek (%s)", type(e).__name__)
            return {"error": True, "unknown": True, "message": (
                "Google na zapis neodpovedel, takze neni jiste, jestli se provedl. "
                "Nez volani zopakujes, precti dokument a over, ze v nem novy obsah neni."
            )}
        if int(e.resp.status) == 400:
            try:
                zmenen = self._nacti(svc, document_id).get("revisionId") != revize
            except (HttpError, *_NEJASNY_VYSLEDEK):
                zmenen = False
            if zmenen:
                return {"error": True, "message": "Dokument mezi ctenim a zapisem nekdo zmenil, nic se nezapsalo. "
                                                  "Precti ho znovu a zapis zopakuj. "
                                                  f"Odpoved Googlu: {_zprava_chyby(e)}"}
        return {"error": True, "message": f"{_zprava_chyby(e)} Nic se nezapsalo."}

    @staticmethod
    def _oddel_cislovany_seznam(obsah: Obsah, misto: _Misto) -> None:
        """Docs novy seznam pripoji k predchozimu stejneho druhu, takze '1.' by pokracovalo treba
        jako '5.'. U cislovaneho ho oddeli prazdny odstavec; u odrazek pripojeni nevadi."""
        prvni = obsah.bloky[0]
        if (isinstance(prvni, Odstavec) and prvni.seznam is not None and prvni.cislovany
                and "bullet" in ((misto.predchozi or {}).get("paragraph") or {})):
            obsah.bloky.insert(0, Odstavec([]))
            obsah.poznamka("Pred cislovany seznam pribyl prazdny odstavec, jinak by navazal na cislovani seznamu nad nim.")

    @staticmethod
    def _co_se_zapsalo(obsah: Obsah) -> dict:
        odstavce = [b for b in obsah.bloky if isinstance(b, Odstavec)]
        tabulky = [b for b in obsah.bloky if isinstance(b, Tabulka)]
        nahled = "\n".join(
            b.text.strip("\t") if isinstance(b, Odstavec) else f"[tabulka {len(b.radky)} x {len(b.radky[0])}]"
            for b in obsah.bloky
        )
        kusy = [k for b in odstavce for k in b.kusy] + [k for t in tabulky for r in t.radky for b in r for k in b]
        return {
            "paragraphs": sum(1 for b in odstavce if b.seznam is None and not b.nadpis),
            "headings": sum(1 for b in odstavce if b.nadpis),
            "list_items": sum(1 for b in odstavce if b.seznam is not None),
            "tables": len(tabulky),
            "links": len({k.link for k in kusy if k.link}),
            "text_preview": nahled[:500] + ("..." if len(nahled) > 500 else ""),
        }
