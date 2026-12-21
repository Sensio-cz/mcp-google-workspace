from typing import Any
from ..server import mcp
from ..services.docs import DocsService

_docs = None


def _get_docs() -> DocsService:
    global _docs
    if _docs is None:
        _docs = DocsService()
    return _docs


@mcp.tool()
async def docs_append_content(
    document_id: str, content: str, content_format: str = "markdown", tab_id: str | None = None
) -> dict[str, Any]:
    """Pridej obsah na KONEC existujiciho Google dokumentu; zbytek dokumentu se nemeni (na rozdil od
    drive_update_file_content, ktery prepise vsechno). Jen Google Docs, ne nahrany .docx.
    content_format 'markdown' (vychozi): nadpisy, odstavce, tucne, kurziva, preskrtnuti, kod, odkazy
    [text](https://...), odrazky, cislovane seznamy, citace a tabulky. Jeden konec radku uvnitr odstavce je
    mezera, odstavce oddeluje prazdny radek; adresa bez [text](...) zustane obycejnym textem.
    'text': kazdy radek je odstavec, zapise se doslova.
    Co nejde prevest presne, je popsane v 'notes' (obrazek se zapise jako odkaz, HTML a cara jako text, smiseny
    seznam dostane jeden styl); co nejde vubec, skonci chybou a nic se nezapise: tabulka v seznamu nebo citaci,
    pres 20 sloupcu nebo 1000 bunek.
    Tabulka se zapisuje nadvakrat (Google jinak nedovoli): kdyz druhy krok selze, vrati se partial=True a volani
    NEOPAKUJ, text uz v dokumentu je (tables_state: 'not_filled' = nastroj tabulky nenaplnil, 'unknown' = nevi se). Pred tabulkou i za ni zustane prazdny radek.
    Dokument s vic kartami (tabs): bez tab_id se nic nezapise a vrati se seznam karet.
    Kdyz dokument mezi ctenim a zapisem nekdo zmeni, nic se nezapise a vrati se chyba.
    Vraci title, tab, webViewLink, written (co se zapsalo), notes a revision_id."""
    return _get_docs().append_content(document_id, content, content_format, tab_id)


@mcp.tool()
async def docs_insert_content(
    document_id: str,
    anchor_text: str,
    content: str,
    position: str = "after",
    content_format: str = "markdown",
    tab_id: str | None = None,
) -> dict[str, Any]:
    """Vloz obsah do existujiciho Google dokumentu pred nebo za zadany text; zbytek se nemeni.
    anchor_text = presny text z jednoho odstavce (i z bunky tabulky), bez znacek markdownu. Obsah se vlozi jako
    samostatne odstavce PRED ('before') nebo ZA ('after', vychozi) CELY ODSTAVEC s timto textem, ne doprostred vety.
    Kdyz text v dokumentu neni nebo je tam vickrat, nic se nezapise a vrati se chyba (u vic vyskytu i s jejich
    seznamem). Zahlavi, zapati, poznamky pod carou a generovany obsah se neprohledavaji. Hleda se ve vsech kartach
    (tabs) dokumentu, tab_id hledani zuzi na jednu. Tabulku do bunky tabulky vlozit nejde.
    Format obsahu, tabulky (partial=True: volani NEOPAKUJ), soubeh a navratova hodnota jako u docs_append_content."""
    return _get_docs().insert_content(document_id, anchor_text, content, position, content_format, tab_id)
