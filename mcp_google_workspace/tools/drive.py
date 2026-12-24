from typing import Any
from ..server import mcp
from ..services.drive import DriveService

_drive = None


def _get_drive() -> DriveService:
    global _drive
    if _drive is None:
        _drive = DriveService()
    return _drive


@mcp.tool()
async def drive_search_files(query: str, page_size: int = 10, shared_drive_id: str | None = None) -> dict[str, Any]:
    """Vyhledej soubory na Google Drive. Pouzij Drive query syntax (name contains 'x', mimeType='...')."""
    return {"files": _get_drive().search_files(query, page_size, shared_drive_id)}


@mcp.tool()
async def drive_read_file_content(file_id: str) -> dict[str, Any]:
    """Precti obsah souboru z Google Drive. Google Docs se exportuji jako markdown, Sheets jako CSV."""
    return _get_drive().read_file_content(file_id)


@mcp.tool()
async def drive_create_folder(folder_name: str, parent_folder_id: str | None = None, shared_drive_id: str | None = None) -> dict[str, Any]:
    """Vytvor slozku na Google Drive."""
    return _get_drive().create_folder(folder_name, parent_folder_id, shared_drive_id)


@mcp.tool()
async def drive_upload_file(filename: str, content_base64: str, parent_folder_id: str | None = None, shared_drive_id: str | None = None) -> dict[str, Any]:
    """Nahraj soubor na Google Drive. Obsah musi byt base64 encoded."""
    return _get_drive().upload_file(filename, content_base64, parent_folder_id, shared_drive_id)


@mcp.tool()
async def drive_update_file_content(
    file_id: str,
    content: str,
    content_mime_type: str = "text/html",
    encoding: str = "utf-8",
    allow_type_change: bool = False,
    expected_modified_time: str | None = None,
) -> dict[str, Any]:
    """DESTRUKTIVNI: prepise CELY obsah existujiciho souboru na Google Drive; ID souboru i odkaz zustavaji.
    U Google dokumentu se nahrane HTML (vychozi) nebo text prevede a nahradi cely dokument: vsechno,
    co v nahranem obsahu neni (zahlavi, zapati, obrazky, navrhy, kotvy komentaru), se ztrati; predchozi
    obsah zustane v historii verzi. Pozor: drive_read_file_content vraci Docs jako markdown, pro zapis
    ho preved na HTML (nebo posli content_mime_type='text/plain'). Typ obsahu podle cile: Docs text/html
    nebo text/plain, Sheets text/csv, Slides pptx (base64). Pred zapisem over nazev souboru
    (vraci se v 'previous'). U obycejneho souboru musi content_mime_type odpovidat typu souboru, jinak
    je potreba allow_type_change=True. expected_modified_time (modifiedTime z drive_search_files)
    odmitne zapis, pokud soubor mezitim nekdo zmenil. encoding: 'utf-8' (content je text) nebo 'base64'."""
    return _get_drive().update_file_content(
        file_id, content, content_mime_type, encoding, allow_type_change, expected_modified_time
    )


@mcp.tool()
async def drive_create_upload_link(
    filename: str,
    size_bytes: int,
    content_mime_type: str | None = None,
    parent_folder_id: str | None = None,
    shared_drive_id: str | None = None,
) -> dict[str, Any]:
    """Nahrani NOVEHO souboru z disku (PDF, video...) bez posilani obsahu v parametru. Vrati jednorazovy
    upload_url; soubor na nej posli sam: curl -sS --fail-with-body -T SOUBOR "$UPLOAD_URL". Zadne dalsi
    prihlaseni neni potreba. size_bytes = presna velikost souboru v bajtech, jinou Google odmitne.
    content_mime_type se jinak urci podle pripony. Soubor na Disku vznikne az po nahrani celeho obsahu;
    vysledek over pres drive_check_upload. upload_url je TAJEMSTVI (kdo ho ma, muze nahrat obsah tvym
    jmenem, az 7 dni): nikam ho nepis ani neposilej, nepouzity zrus: curl -sS -X DELETE "$UPLOAD_URL"."""
    return _get_drive().create_upload_link(filename, size_bytes, content_mime_type, parent_folder_id, shared_drive_id)


@mcp.tool()
async def drive_create_update_link(
    file_id: str,
    size_bytes: int,
    content_mime_type: str,
    allow_type_change: bool = False,
    expected_modified_time: str | None = None,
) -> dict[str, Any]:
    """DESTRUKTIVNI: vrati jednorazovy upload_url, na ktery posles soubor z disku a tim prepises CELY obsah
    existujiciho souboru; ID, odkaz, nazev i sdileni zustavaji. Postup nahrani a zachazeni s odkazem jako
    u drive_create_upload_link. Pred nahranim over nazev souboru v 'previous'. Typ musi odpovidat souboru,
    jinak je potreba allow_type_change=True. U Google dokumentu, tabulky a prezentace se obsah prevede a vse,
    co v nem neni (obrazky, zahlavi, navrhy, kotvy komentaru), se ztrati; typ napr. text/html pro Docs,
    text/csv pro Sheets, pptx pro Slides.
    expected_modified_time (modifiedTime z drive_search_files) odmitne vydat odkaz, kdyz soubor mezitim
    nekdo zmenil. Kontroly plati k okamziku vydani odkazu, proto nahraj hned a pak zavolej
    drive_check_upload s previous_revision_count = previous.revisionCount: pozna, jestli jsi mezitim
    neprepsal cizi zmenu."""
    return _get_drive().create_update_link(
        file_id, size_bytes, content_mime_type, allow_type_change, expected_modified_time
    )


@mcp.tool()
async def drive_check_upload(
    upload_url: str, expected_md5: str | None = None, previous_revision_count: int | None = None
) -> dict[str, Any]:
    """Stav nahravani pres upload_url. status: waiting (nic neprislo), in_progress (received_bytes),
    complete, failed, cancelled, expired, unknown (zkus znovu). Prerusene nahravani: posli cely soubor
    znovu na stejny odkaz. U complete vraci 'file' (id, size,
    md5Checksum, webViewLink...), md5_matches (proti expected_md5, MD5 mistniho souboru),
    changed_since_upload (nekdo soubor zmenil az po nahrani) a u prepisu s previous_revision_count
    overwrote_foreign_change: true = mezi vydanim odkazu a nahranim soubor zmenil nekdo jiny a jeho verze
    je ted jen v historii verzi, rekni to uzivateli. null = nekontrolovalo se
    (novy soubor, chybi parametr) nebo se neda zjistit (Google dokumenty, soubor se menil i po nahrani, 100 a vic verzi)."""
    return _get_drive().check_upload(upload_url, expected_md5, previous_revision_count)


@mcp.tool()
async def drive_move_file(file_id: str, new_parent_id: str, remove_from_parent_id: str | None = None) -> dict[str, Any]:
    """Presun soubor nebo slozku na Google Drive do jine slozky. Nic se nekopiruje: ID i odkaz zustavaji.
    new_parent_id = ID cilove slozky, sdileneho disku nebo 'root' (Muj disk). Soubor se odebere ze vsech
    soucasnych slozek (Drive dovoli jen jednoho rodice). remove_from_parent_id jen u starsich souboru
    s vic rodici: odebere ten jeden; kdyby krome cile zustal jiny rodic, zapis se odmitne.
    Soubor cizi osoby (sdileny se mnou) Drive presunout nedovoli, vrati se chyba s radou udelat zkratku.
    Pozor: s rodicem se meni zdedena opravneni, po presunu muze soubor (u slozky i jeji obsah)
    videt nekdo jiny nez predtim. Slozku z Meho disku na sdileny disk Drive presunout nedovoli.
    Vraci id, name, parents (nove slozky), webViewLink, previous_parents a changed."""
    return _get_drive().move_file(file_id, new_parent_id, remove_from_parent_id)


@mcp.tool()
async def drive_delete_file(file_id: str) -> dict[str, Any]:
    """Presun soubor nebo slozku na Google Drive do kose; u slozky jde do kose i jeji obsah. Nemaze natrvalo:
    obnovit jde v kosi Disku, Google ho po 30 dnech smaze. Kdo mel k souboru pristup, otevre ho i z kose.
    V Mem disku to smi jen vlastnik, na sdilenem disku Spravce obsahu nebo Spravce disku; jinak se vrati
    chyba a nic se nezmeni. Vraci id, name, trashed a changed (false = v kosi uz byl).
    drive_search_files vraci i soubory v kosi; bez nich hledej s 'and trashed=false'."""
    return _get_drive().delete_file(file_id)


@mcp.tool()
async def drive_list_shared_drives(page_size: int = 100) -> dict[str, Any]:
    """Vypis sdilene disky na Google Drive."""
    return {"drives": _get_drive().list_shared_drives(page_size)}


@mcp.tool()
async def drive_create_comment(file_id: str, content: str, quoted_text: str | None = None) -> dict[str, Any]:
    """Pridej komentar k souboru na Google Drive (Docs, Sheets, Slides i obycejne soubory), pod jmenem
    prihlaseneho uzivatele. Komentar uvidi kazdy, kdo ma k souboru pristup. quoted_text = citat z dokumentu,
    ke kteremu komentar patri; Google komentar zalozeny pres API v Docs nepripne ke zvyraznenemu textu,
    proto se citat vlozi na zacatek textu komentare ('K textu: ...')."""
    return _get_drive().create_comment(file_id, content, quoted_text)


@mcp.tool()
async def drive_list_comments(file_id: str, page_size: int = 100) -> dict[str, Any]:
    """Vypis komentare k souboru na Google Drive (text, autor, vyreseno, citat, odpovedi)."""
    return {"comments": _get_drive().list_comments(file_id, page_size)}
