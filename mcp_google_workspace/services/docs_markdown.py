"""Prevod vstupu (prosty text nebo markdown) na bloky, ze kterych docs.py sklada zapis.

Zasada: nic se nezahodi tise. Co v Google dokumentu nema obdobu, zapise se nahradnim
zpusobem a prida se upozorneni do `poznamky`; co nahradit nejde, skonci ValueError jeste
pred zapisem. Neznamy prvek markdownu je chyba, ne preskoceni.
"""
import re
from dataclasses import dataclass, field, replace

from markdown_it import MarkdownIt
from markdown_it.rules_block.table import escapedSplit
from markdown_it.tree import SyntaxTreeNode

MAX_SLOUPCU = 20  # vic jich nedovoli ani editor Docs
MAX_BUNEK = 1000
# Za hranici zanoreni markdown-it zbytek vstupu potichu zahodi (vychozi je 20, tedy uz desata
# uroven seznamu). Hranice je proto vyssi a vstup, ktery se k ni priblizi, se odmitne.
_MAX_NESTING = 100
MAX_UROVEN = 8  # Docs maji devet urovni seznamu (0 az 8)

# Tyhle znaky Docs API z vkladaneho textu samo vyhodi (dokumentace InsertTextRequest).
# Tim by obsah tise zmizel a vsechny dalsi indexy by se posunuly, proto je odmitame predem.
_ZAHAZOVANE = re.compile("[\x00-\x08\x0c-\x1f\ue000-\uf8ff\ud800-\udfff]")
_KONCE_RADKU = re.compile("\r\n|[\r\x85\u2028\u2029]")
_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_POVOLENE_ODKAZY = ("http://", "https://", "mailto:", "tel:")


@dataclass(frozen=True)
class Kus:
    """Usek textu s jednim formatovanim."""

    text: str
    bold: bool = False
    italic: bool = False
    strike: bool = False
    code: bool = False
    link: str | None = None


@dataclass
class Odstavec:
    kusy: list[Kus]
    nadpis: int = 0
    seznam: int | None = None  # poradi seznamu ve vstupu; None = neni polozka
    cislovany: bool = False
    uroven: int = 0
    odsazeni: int = 0

    @property
    def text(self) -> str:
        return "\t" * (self.uroven if self.seznam is not None else 0) + "".join(k.text for k in self.kusy)


@dataclass
class Tabulka:
    radky: list[list[list[Kus]]]
    zarovnani: list[str | None]


@dataclass
class Obsah:
    bloky: list[Odstavec | Tabulka] = field(default_factory=list)
    poznamky: list[str] = field(default_factory=list)

    def poznamka(self, text: str) -> None:
        if text not in self.poznamky:
            self.poznamky.append(text)


def _zkontroluj_znaky(text: str) -> None:
    m = _ZAHAZOVANE.search(text)
    if m:
        raise ValueError(
            f"Obsah obsahuje znak U+{ord(m.group()):04X}, ktery Google Docs z textu vyhazuje "
            "(ridici znak nebo znak ze soukrome oblasti Unicode). Odstran ho nebo nahrad; nic se nezapsalo."
        )


def preved(content: str, content_format: str) -> Obsah:
    if content_format not in ("markdown", "text"):
        raise ValueError(f"Nepodporovany content_format: {content_format!r} (povolene: 'markdown', 'text')")
    content = _KONCE_RADKU.sub("\n", content or "")
    _zkontroluj_znaky(content)
    if not content.strip():
        raise ValueError("Prazdny obsah: neni co zapsat")

    if content_format == "text":
        return Obsah([Odstavec([Kus(r)] if r else []) for r in content.strip("\n").split("\n")])

    obsah = _Markdown(content).obsah
    if not obsah.bloky:
        raise ValueError("Obsah nema nic, co by slo zapsat")
    return obsah


class _Markdown:
    def __init__(self, zdroj: str):
        self.radky_zdroje = zdroj.split("\n")
        self.obsah = Obsah()
        self._seznamu = 0
        # `reference` vypnute schvalne: definice "[x]: adresa" by z vystupu zmizela beze stopy.
        md = MarkdownIt("commonmark", {"maxNesting": _MAX_NESTING}).enable(["table", "strikethrough"]).disable("reference")
        tokeny = md.parse(zdroj)
        if any(t.level >= _MAX_NESTING - 10 for t in tokeny):
            raise ValueError("Obsah je prilis hluboko zanoreny (seznamy nebo citace). Nic se nezapsalo.")
        self._bloky(SyntaxTreeNode(tokeny).children, 0)

    # -- bloky ---------------------------------------------------------------

    def _bloky(self, uzly, citace: int) -> None:
        for u in uzly:
            if u.type == "bullet_list" or u.type == "ordered_list":
                if citace:
                    self.obsah.poznamka("Seznam uvnitr citace se zapsal jako obycejny seznam.")
                self._seznam(u)
            elif u.type == "blockquote":
                self._bloky(u.children, citace + 1)
            elif u.type == "table":
                if citace:
                    raise ValueError("Tabulka uvnitr citace neni podporovana; dej ji mimo citaci. Nic se nezapsalo.")
                self.obsah.bloky.append(self._tabulka(u))
            else:
                self.obsah.bloky.append(Odstavec(
                    self._list_kusu(u), nadpis=int(u.tag[1]) if u.type == "heading" else 0, odsazeni=citace,
                ))

    def _list_kusu(self, u) -> list[Kus]:
        """Obsah bloku, ktery uz neobsahuje dalsi bloky."""
        if u.type in ("paragraph", "heading"):
            return self._inline(u.children[0].children) if u.children else []
        if u.type in ("fence", "code_block"):
            if u.info.strip():
                self.obsah.poznamka(f"Oznaceni jazyka bloku kodu ({u.info.strip()}) se do dokumentu nezapsalo.")
            return self._kus(u.content.rstrip("\n"), Kus("", code=True))
        if u.type == "hr":
            self.obsah.poznamka("Vodorovnou caru Docs API vlozit neumi, zapsala se jako text '---'.")
            return [Kus("---")]
        if u.type == "html_block":
            self.obsah.poznamka("HTML se neprevadi, zapsalo se doslovne jako text.")
            return self._kus(u.content.rstrip("\n"), Kus(""))
        raise ValueError(f"Nepodporovany prvek markdownu: {u.type}. Nic se nezapsalo.")

    # -- seznamy -------------------------------------------------------------

    def _seznam(self, u) -> None:
        self._seznamu += 1
        cislovane = [s for s in u.walk() if s.type == "ordered_list"]
        # Docs API neumi nastavit pocatecni cislo; doslovna cisla jsou lepsi nez spatna.
        doslovne = any(int(s.attrs.get("start", 1)) != 1 for s in cislovane)
        cislovany = u.type == "ordered_list"
        if doslovne:
            self.obsah.poznamka(
                "Seznam necislovany od 1 Docs API zalozit neumi; zapsal se jako odstavce s cisly primo v textu."
            )
        elif any(s.type != u.type for s in u.walk() if s.type in ("ordered_list", "bullet_list")):
            self.obsah.poznamka(
                "Seznam michal odrazky a cislovani; cely dostal jeden styl podle nejvyssi urovne, "
                "jinak by se rozbilo cislovani."
            )
        self._polozky(u, 0, cislovany, doslovne)

    def _polozky(self, seznam, uroven: int, cislovany: bool, doslovne: bool) -> None:
        if uroven > MAX_UROVEN:
            self.obsah.poznamka(f"Docs maji nejvys {MAX_UROVEN + 1} urovni seznamu, hlubsi polozky zustaly na posledni.")
        for poradi, polozka in enumerate(seznam.children):
            znacka = ""
            if doslovne:
                znacka = (f"{int(seznam.attrs.get('start', 1)) + poradi}{polozka.markup} "
                          if seznam.type == "ordered_list" else "- ")
            self._polozka(polozka, uroven, cislovany, znacka)

    def _polozka(self, polozka, uroven: int, cislovany: bool, znacka: str) -> None:
        def nova(kusy: list[Kus]) -> Odstavec:
            if znacka:
                o = Odstavec(kusy, odsazeni=uroven + 1)
            else:
                o = Odstavec(kusy, seznam=self._seznamu, cislovany=cislovany, uroven=min(uroven, MAX_UROVEN))
            self.obsah.bloky.append(o)
            return o

        aktualni = nova([Kus(znacka)] if znacka else [])
        ma_text = False
        for u in polozka.children:
            if u.type in ("bullet_list", "ordered_list"):
                self._polozky(u, uroven + 1, cislovany, bool(znacka))
                aktualni = None
                continue
            if u.type == "table":
                raise ValueError("Tabulka uvnitr seznamu neni podporovana; dej ji mimo seznam. Nic se nezapsalo.")
            if u.type == "blockquote":
                raise ValueError("Citace uvnitr seznamu neni podporovana; dej ji mimo seznam. Nic se nezapsalo.")
            kusy = self._list_kusu(u)
            if u.type == "heading":
                self.obsah.poznamka("Nadpis uvnitr polozky seznamu se zapsal tucne, ne jako nadpis.")
                kusy = [replace(k, bold=True) for k in kusy]
            if aktualni is None:
                self.obsah.poznamka("Text za vnorenym seznamem se zapsal jako dalsi polozka seznamu.")
                aktualni = nova([])
            elif ma_text:
                # Dalsi odstavec teze polozky: mekky zalom, novy odstavec by dostal vlastni odrazku.
                aktualni.kusy.append(Kus("\v"))
            elif kusy:
                # Uvodni tabulator (napr. z entity &#9;) by Docs vzaly jako uroven zanoreni.
                kusy[0] = replace(kusy[0], text=kusy[0].text.lstrip("\t"))
            aktualni.kusy.extend(kusy)
            ma_text = True

    # -- tabulky -------------------------------------------------------------

    def _tabulka(self, u) -> Tabulka:
        radky, zarovnani = [], []
        for tr in (r for cast in u.children for r in cast.children):
            cislo = tr.map[0]
            bunky = escapedSplit(self.radky_zdroje[cislo].strip())
            if bunky and bunky[0] == "":
                bunky.pop(0)
            if bunky and bunky[-1] == "":
                bunky.pop()
            if len(bunky) > len(tr.children):
                # Markdown prebytecne bunky potichu zahazuje.
                raise ValueError(
                    f"Radek {cislo + 1} vstupu ma vic bunek ({len(bunky)}) nez hlavicka tabulky "
                    f"({len(tr.children)}). Svislitko v textu zapis jako \\|. Nic se nezapsalo."
                )
            radek = []
            for b in tr.children:
                kusy = self._inline(b.children[0].children) if b.children else []
                radek.append([replace(k, bold=True) for k in kusy] if b.type == "th" else kusy)
                if b.type == "th":
                    styl = str(b.attrs.get("style", ""))
                    zarovnani.append({"text-align:center": "CENTER", "text-align:right": "END"}.get(styl))
            radky.append(radek)
        if len(radky[0]) > MAX_SLOUPCU or len(radky) * len(radky[0]) > MAX_BUNEK:
            raise ValueError(
                f"Tabulka {len(radky)} x {len(radky[0])} je moc velka (nejvys {MAX_SLOUPCU} sloupcu "
                f"a {MAX_BUNEK} bunek). Rozdel ji, nebo data dej do Google tabulky. Nic se nezapsalo."
            )
        return Tabulka(radky, zarovnani)

    # -- text uvnitr bloku ---------------------------------------------------

    @staticmethod
    def _kus(text: str, vzor: Kus) -> list[Kus]:
        text = _KONCE_RADKU.sub("\n", text).replace("\n", "\v")  # napr. z entity &#10;
        _zkontroluj_znaky(text)
        return [replace(vzor, text=text)] if text else []

    def _inline(self, uzly, vzor: Kus = Kus("")) -> list[Kus]:
        kusy: list[Kus] = []
        for u in uzly:
            if u.type == "text":
                kusy += self._kus(u.content, vzor)
            elif u.type == "softbreak":
                kusy += self._kus(" ", vzor)
            elif u.type == "hardbreak":
                kusy += self._kus("\v", vzor)
            elif u.type == "code_inline":
                kusy += self._kus(u.content, replace(vzor, code=True))
            elif u.type == "strong":
                kusy += self._inline(u.children, replace(vzor, bold=True))
            elif u.type == "em":
                kusy += self._inline(u.children, replace(vzor, italic=True))
            elif u.type == "s":
                kusy += self._inline(u.children, replace(vzor, strike=True))
            elif u.type == "html_inline":
                if _BR.fullmatch(u.content):
                    kusy += self._kus("\v", vzor)
                else:
                    self.obsah.poznamka("HTML se neprevadi, zapsalo se doslovne jako text.")
                    kusy += self._kus(u.content, vzor)
            elif u.type == "link":
                kusy += self._odkaz(self._inline(u.children, vzor), str(u.attrs.get("href", "")), vzor)
                self._titulek(u)
            elif u.type == "image":
                self.obsah.poznamka("Obrazek se nevklada, zapsal se jako odkaz s jeho popiskem.")
                kusy += self._odkaz(self._kus(u.content, vzor), str(u.attrs.get("src", "")), vzor)
                self._titulek(u)
            else:
                raise ValueError(f"Nepodporovany prvek markdownu: {u.type}. Nic se nezapsalo.")
        return kusy

    def _titulek(self, u) -> None:
        if u.attrs.get("title"):
            self.obsah.poznamka(f"Titulek odkazu ({u.attrs['title']}) se nezapsal, Docs ho nemaji.")

    def _odkaz(self, kusy: list[Kus], adresa: str, vzor: Kus) -> list[Kus]:
        if not adresa:
            self.obsah.poznamka("Odkaz bez adresy se zapsal jen jako text.")
            return kusy
        if not adresa.lower().startswith(_POVOLENE_ODKAZY):
            self.obsah.poznamka(f"Adresa {adresa} neni http, https, mailto ani tel; zapsala se do textu v zavorce.")
            return kusy + self._kus(f" ({adresa})" if kusy else adresa, vzor)
        kusy = kusy or self._kus(adresa, vzor)
        if any(k.link for k in kusy):  # obrazek uvnitr odkazu: adresa obrazku uz na textu je
            return kusy + self._kus(f" ({adresa})", replace(vzor, link=adresa))
        return [replace(k, link=adresa) for k in kusy]
