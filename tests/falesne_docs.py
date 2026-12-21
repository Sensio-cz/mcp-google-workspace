"""Falesna sluzba Google Docs: batchUpdate opravdu provede nad modelem dokumentu.

Testy tak kontroluji vysledny dokument, ne jen tvar pozadavku. Chovani je opsane
z dokumentace Docs API (discovery docs v1 a navody tables, lists, structure):
- indexy v jednotkach UTF-16, telo zacina zlomem oddilu na 0 a odstavcem na 1;
- insertText dedi styl odstavce i odrazku z mista vlozeni; styl nese koncovy \\n, takze
  puvodni headingId zustava u kusu s puvodnim koncovym znakem (prisnejsi z moznych vykladu);
- insertTable vlozi pred tabulku \\n, tabulka tedy zacina na index + 1; tabulku nejde
  ve stejnem batchUpdate naplnit;
- createParagraphBullets urci uroven podle uvodnich tabulatoru, smaze je a pripoji odstavce
  k predchozimu seznamu stejneho presetu;
- requiredRevisionId musi sedet, jinak 400 a nic se neprovede;
- kazdy pozadavek se kontroluje proti schematu Docs API v1 (discovery pribalene ke knihovne
  googleapiclient): neznama pole, spatne typy, hodnoty mimo vycet a neznama jmena ve `fields`.
Neni to dukaz o skutecnem Docs API, jen o tom, ze kod odpovida jeho dokumentaci.
"""
import copy
import json
from unittest.mock import MagicMock

from googleapiclient.discovery_cache import get_static_doc
from googleapiclient.errors import HttpError

SCHEMATA = json.loads(get_static_doc("docs", "v1"))["schemas"]
TYPY = {"string": str, "integer": int, "boolean": bool, "number": (int, float)}


OSOBA = "\ue907"  # v modelu jeden znak, z get() jde jako prvek person bez textu


def over_schema(hodnota, schema, cesta=""):
    if "$ref" in schema:
        schema = SCHEMATA[schema["$ref"]]
    typ = schema["type"]
    if typ == "object":
        assert isinstance(hodnota, dict), cesta
        for k, v in hodnota.items():
            assert k in schema["properties"], f"{cesta}.{k} Docs API nezna"
            over_schema(v, schema["properties"][k], f"{cesta}.{k}")
        if "fields" in hodnota:
            styl = SCHEMATA["ParagraphStyle" if "paragraphStyle" in hodnota else "TextStyle"]["properties"]
            assert set(hodnota["fields"].split(",")) <= set(styl), cesta
    elif typ == "array":
        for i, v in enumerate(hodnota):
            over_schema(v, schema["items"], f"{cesta}[{i}]")
    else:
        assert type(hodnota) in (TYPY[typ] if isinstance(TYPY[typ], tuple) else (TYPY[typ],)), cesta
        assert hodnota in schema.get("enum", [hodnota]), f"{cesta}: {hodnota}"


def jednotky(text):
    b = text.encode("utf-16-le")
    return [b[i:i + 2] for i in range(0, len(b), 2)]


def http_chyba(status, zprava="x", reason=None):
    telo = {"error": {"code": status, "message": zprava, "details": [{"reason": reason}] if reason else []}}
    return HttpError(MagicMock(status=status, reason=zprava), json.dumps(telo).encode())


class Odst:
    def __init__(self, text="", styl=None, odrazka=None, heading_id=None, text_styl=None):
        self.znaky = [(u, dict(text_styl or {})) for u in jednotky(text)]
        self.nl_styl = dict(text_styl or {})
        self.styl = {"namedStyleType": "NORMAL_TEXT", **(styl or {})}
        self.odrazka = odrazka  # {"list", "preset", "uroven"}
        self.heading_id = heading_id

    @property
    def text(self):
        return b"".join(u for u, _ in self.znaky).decode("utf-16-le")

    @property
    def delka(self):
        return len(self.znaky) + 1

    def useky(self):
        """[(text, styl)] slouceno podle stylu."""
        vys = []
        for u, s in self.znaky:
            if vys and vys[-1][1] == s and OSOBA.encode("utf-16-le") not in (vys[-1][0], u):
                vys[-1][0] += u
            else:
                vys.append([u, s])
        return [(t.decode("utf-16-le"), s) for t, s in vys]

    def json(self, od):
        prvky, i = [], od
        for t, s in self.useky() + [("\n", self.nl_styl)]:
            n = len(jednotky(t))
            obsah = {"person": {}} if t == OSOBA else {"textRun": {"content": t, "textStyle": s}}
            prvky.append({"startIndex": i, "endIndex": i + n, **obsah})
            i += n
        p = {"elements": prvky, "paragraphStyle": dict(self.styl)}
        if self.heading_id:
            p["paragraphStyle"]["headingId"] = self.heading_id
        if self.odrazka:
            p["bullet"] = {"listId": self.odrazka["list"], "nestingLevel": self.odrazka["uroven"]}
        return {"startIndex": od, "endIndex": od + self.delka, "paragraph": p}


class Tab:
    def __init__(self, radky, sloupce, nova=False):
        self.bunky = [[[Odst()] for _ in range(sloupce)] for _ in range(radky)]
        self.nova = nova

    @property
    def texty(self):
        return [["\n".join(o.text for o in b) for b in r] for r in self.bunky]

    @property
    def delka(self):
        return 2 + sum(1 + sum(1 + sum(p.delka for p in b) for b in r) for r in self.bunky)

    def json(self, od):
        i, radky = od + 1, []
        for r in self.bunky:
            radek = {"startIndex": i, "tableCells": []}
            i += 1
            for b in r:
                bunka = {"startIndex": i, "content": obsah_json(b, i + 1)}
                i += 1 + sum(p.delka for p in b)
                radek["tableCells"].append({**bunka, "endIndex": i})
            radky.append({**radek, "endIndex": i})
        return {"startIndex": od, "endIndex": i + 1,
                "table": {"rows": len(radky), "columns": len(radky[0]["tableCells"]), "tableRows": radky}}


class Toc:
    def __init__(self, *texty):
        self.odst = [Odst(t) for t in texty]

    @property
    def delka(self):
        return 2 + sum(o.delka for o in self.odst)

    def json(self, od):
        return {"startIndex": od, "endIndex": od + self.delka, "tableOfContents": {"content": obsah_json(self.odst, od + 1)}}


def obsah_json(prvky, od):
    vys = []
    for p in prvky:
        vys.append(p.json(od))
        od += p.delka
    return vys


class Karta:
    def __init__(self, tab_id, title, prvky, deti=()):
        self.id, self.title, self.prvky, self.deti = tab_id, title, list(prvky), list(deti)

    def vsechny(self):
        yield self
        for d in self.deti:
            yield from d.vsechny()

    def json(self):
        zlom = {"endIndex": 1, "sectionBreak": {}}  # nulovy startIndex Google neposila
        return {"tabProperties": {"tabId": self.id, "title": self.title},
                "documentTab": {"body": {"content": [zlom] + obsah_json(self.prvky, 1)}},
                "childTabs": [d.json() for d in self.deti]}

    def odstavce(self):
        """(odstavec, jeho zacatek, seznam, pozice v nem, v tabulce?) i pro bunky."""
        def projdi(prvky, od, v_tabulce):
            for i, p in enumerate(prvky):
                if isinstance(p, Odst):
                    yield p, od, prvky, i, v_tabulce
                elif isinstance(p, Tab):
                    j = od + 1
                    for r in p.bunky:
                        j += 1
                        for b in r:
                            yield from projdi(b, j + 1, p)
                            j += 1 + sum(x.delka for x in b)
                od += p.delka
        yield from projdi(self.prvky, 1, None)

    @property
    def texty(self):
        return [p.text if isinstance(p, Odst) else p.texty if isinstance(p, Tab) else "TOC" for p in self.prvky]


class FalesneDocs:
    """Podstrci se misto DocsService.service."""

    def __init__(self, *karty, revize="r1"):
        self.karty, self.cislo, self.revize = list(karty), 1, revize
        self.zapisy, self.cteni = [], []
        self.po_cteni = {}  # poradi cteni (od 1) -> funkce, napr. cizi zmena
        self.pred_zapisem = {}  # poradi zapisu -> vyjimka
        self.po_zapisu = {}  # poradi zapisu -> vyjimka az po provedeni, nebo funkce

    def documents(self):
        return self

    def cizi_zmena(self, uprav=lambda: None):
        uprav()
        self._nova_revize()

    def _nova_revize(self):
        self.cislo += 1
        self.revize = f"r{self.cislo}"

    def get(self, **kw):
        def proved():
            self.cteni.append(kw)
            assert kw["includeTabsContent"] is True
            assert kw["suggestionsViewMode"] == "SUGGESTIONS_INLINE"
            d = {"documentId": kw["documentId"], "title": "Smlouva", "tabs": [k.json() for k in self.karty]}
            if self.revize:
                d["revisionId"] = self.revize
            self.po_cteni.get(len(self.cteni), lambda: None)()
            return d
        return MagicMock(execute=proved)

    def batchUpdate(self, documentId, body):
        def proved():
            over_schema(body, {"$ref": "BatchUpdateDocumentRequest"})
            self.zapisy.append(body)
            n = len(self.zapisy)
            if n in self.pred_zapisem:
                raise self.pred_zapisem[n]
            if body["writeControl"] != {"requiredRevisionId": self.revize}:
                raise http_chyba(400, "The required revision ID does not match the latest revision.")
            zaloha = copy.deepcopy(self.karty)
            try:
                for r in body["requests"]:
                    ((typ, telo),) = r.items()
                    getattr(self, "_" + typ)(**copy.deepcopy(telo))
            except Exception:
                self.karty = zaloha
                raise
            for k in self._vse():
                for p in k.prvky:
                    if isinstance(p, Tab):
                        p.nova = False
            self._nova_revize()
            odpoved = self._posli_odpoved(documentId)
            potom = self.po_zapisu.get(n)
            if isinstance(potom, Exception):
                raise potom
            if potom:
                potom()
            return odpoved
        return MagicMock(execute=proved)

    def _posli_odpoved(self, document_id):
        return {"documentId": document_id, "writeControl": {"requiredRevisionId": self.revize}}

    # -- provadeni pozadavku --

    def _vse(self):
        return [k for hlavni in self.karty for k in hlavni.vsechny()]

    def _karta(self, tab_id):
        return next(k for k in self._vse() if k.id == tab_id)

    def _najdi(self, misto):
        for p, od, seznam, i, tabulka in self._karta(misto["tabId"]).odstavce():
            if od <= misto["index"] < od + p.delka:
                return p, misto["index"] - od, seznam, i, tabulka
        raise http_chyba(400, f"index {misto['index']} neni uvnitr odstavce")

    def _rozsah(self, r):
        """[(odstavec, od, do)] prekryte rozsahem, meze vcetne koncoveho znaku."""
        assert r["startIndex"] < r["endIndex"], "prazdny rozsah Docs API odmitne"
        vys = []
        konec = 0
        for p, od, *_ in self._karta(r["tabId"]).odstavce():
            konec = max(konec, od + p.delka)
            a, b = max(od, r["startIndex"]), min(od + p.delka, r["endIndex"])
            if a < b:
                vys.append((p, a - od, b - od))
        if r["endIndex"] > konec:
            raise http_chyba(400, "rozsah konci za dokumentem")
        return vys

    def _insertText(self, location, text):
        assert text, "prazdny text Docs API odmitne"
        p, posun, seznam, i, tabulka = self._najdi(location)
        if tabulka is not None and tabulka.nova:
            raise http_chyba(400, "tabulku nejde zalozit a naplnit v jednom batchUpdate")
        styl = dict(p.znaky[posun - 1][1] if posun else p.nl_styl)
        styl.pop("link", None)
        cast = [[(u, dict(styl)) for u in jednotky(t)] for t in text.split("\n")]
        zbytek = p.znaky[posun:]
        nove = []
        zacatek = p.znaky[:posun]
        for c in cast[:-1]:
            n = Odst()
            n.znaky, n.nl_styl = zacatek + c, dict(styl)
            n.styl, n.odrazka = dict(p.styl), copy.copy(p.odrazka)
            nove.append(n)
            zacatek = []
        p.znaky = zacatek + cast[-1] + zbytek
        seznam[i:i] = nove

    def _insertTable(self, location, rows, columns):
        p, posun, seznam, i, tabulka = self._najdi(location)
        assert tabulka is None
        pred = Odst()
        pred.znaky, pred.styl, pred.odrazka = p.znaky[:posun], dict(p.styl), copy.copy(p.odrazka)
        p.znaky = p.znaky[posun:]
        seznam[i:i] = [pred, Tab(rows, columns, nova=True)]

    def _updateParagraphStyle(self, range, paragraphStyle, fields):
        for p, *_ in self._rozsah(range):
            for f in fields.split(","):
                p.styl.pop(f, None)
                if f in paragraphStyle:
                    p.styl[f] = paragraphStyle[f]

    def _updateTextStyle(self, range, textStyle, fields):
        for p, a, b in self._rozsah(range):
            styly = [s for _, s in p.znaky[a:b]] + ([p.nl_styl] if b == p.delka else [])
            for s in styly:
                for f in fields.split(","):
                    s.pop(f, None)
                    if f in textStyle:
                        s[f] = textStyle[f]

    def _deleteParagraphBullets(self, range):
        for p, *_ in self._rozsah(range):
            if p.odrazka:
                p.odrazka = None
                p.styl["indentStart"] = "zbytek po odrazce"

    def _createParagraphBullets(self, range, bulletPreset):
        cile = [p for p, *_ in self._rozsah(range)]
        vse = [p for p, *_ in self._karta(range["tabId"]).odstavce()]
        prvky = self._karta(range["tabId"]).prvky
        seznam = None
        if cile[0] in prvky:
            i = prvky.index(cile[0])
            pred = prvky[i - 1] if i else None
            if isinstance(pred, Odst) and pred.odrazka and pred.odrazka["preset"] == bulletPreset:
                seznam = pred.odrazka["list"]
        seznam = seznam or f"novy{len({p.odrazka['list'] for p in vse if p.odrazka})}"
        for p in cile:
            uroven = 0
            while p.znaky and p.znaky[0][0] == jednotky("\t")[0]:
                p.znaky.pop(0)
                uroven += 1
            p.odrazka = {"list": seznam, "preset": bulletPreset, "uroven": uroven}
