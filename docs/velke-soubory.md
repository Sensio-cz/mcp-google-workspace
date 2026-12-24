# Nahrávání velkých souborů na Google Disk

`drive_upload_file` a `drive_update_file_content` berou obsah jako parametr nástroje. Agent tak
spolehlivě nenahraje ani PDF o velikosti 1,2 MB. Tady obsah přes parametr nejde: nástroj vrátí
jednorázový odkaz a soubor na něj pošle klient sám běžným HTTP požadavkem.

## Postup

1. Zjisti velikost a MD5 souboru: `stat -c %s soubor.pdf`, `md5sum soubor.pdf`.
2. Nový soubor: `drive_create_upload_link(filename, size_bytes, parent_folder_id)`.
   Přepis: `drive_create_update_link(file_id, size_bytes, content_mime_type, expected_modified_time)`
   a podle `previous.name` ověř, že jde o správný soubor.
3. Hned nahraj: `curl -sS --fail-with-body -T soubor.pdf "$UPLOAD_URL"`. Přihlášení není potřeba.
4. Ověř: `drive_check_upload(upload_url, expected_md5)`, u přepisu navíc
   `previous_revision_count` = `previous.revisionCount`. Hotovo je při `status: complete`
   a `md5_matches: true`.
5. Když odkaz nepoužiješ, zruš ho: `curl -sS -X DELETE "$UPLOAD_URL"` (odpověď 499 je v pořádku).

Přerušené nahrávání: `drive_check_upload` vrátí `in_progress` a `received_bytes`. Pošli celý soubor
znovu na stejný odkaz. Když odkaz neplatí a jde o přepis, dej novému do `expected_modified_time`
čas z `previous` prvního odkazu, jinak by se cizí změna mezitím nepoznala.

## Odkaz je tajemství

Kdo ho má, nahraje obsah jménem uživatele, který si ho vyžádal. Nepatří do zpráv, logů ani do gitu.
Server ho neloguje a v chybách neopakuje; proto se tu nepoužívá `httpx`, který na úrovni INFO
zapisuje celé adresy.

## Co hlídá Google (změřeno 24. 12. 2026 na vlastních souborech v Mém disku)

| Otázka | Výsledek |
|---|---|
| Stačí odkaz bez přihlášení? | Ano. Průvodce Drive API to výslovně neříká, změřeno. |
| Jak dlouho platí? | Týden (průvodce Drive API, neměřeno). Zkrátit nejde, jen zrušit přes DELETE. |
| Jiná velikost než ohlášená | HTTP 400, soubor se nezmění a odkaz je mrtvý. |
| Jiný typ v PUT požadavku | Ignoruje se, platí typ z vydání odkazu. |
| Typ `application/octet-stream` | Google si typ odvodí z přípony názvu (změřeno na docx). |
| Celý soubor znovu na přerušenou relaci | Projde, MD5 sedí. |
| Druhé nahrání na použitý odkaz | Vrátí 200 s původním výsledkem, obsah se nezmění. |
| Změna souboru mezi vydáním odkazu a nahráním | **Google ji nezachytí** a přepíše ji. |

Poslední řádek je rozdíl proti `drive_update_file_content`, kde mezi kontrolou a zápisem není prostor.
Tady `expected_modified_time` platí k vydání odkazu. `drive_check_upload` proto porovná počet verzí
při vydání odkazu a po nahrání. Pozná tak, že se přepsala cizí změna (`overwrote_foreign_change: true`),
ale zabránit tomu neumí.
Přepsaná verze zůstává v historii; u běžných souborů ji Drive po čase maže. U Google dokumentů
vrací kontrola `null`, protože nemají MD5 ani `headRevisionId`. `null` vrátí i tehdy, když po
nahrání přibylo víc verzí, nebo jich soubor má 100 a víc.

Počítá se, neřadí podle času: čas verze si klient může nastavit sám (třeba synchronizace) a cizí verze se
starým časem by se v historii zařadila před výchozí (změřeno). Krajní případ: když Drive mezi vydáním odkazu
a kontrolou zrovna smaže starou verzi, počet se vyrovná a cizí změna se nepozná. Proto nahrávej a kontroluj hned.

Obsah souboru Google nekontroluje: typ je jen ohlášený údaj.

## Proč ne přes náš server

Nahrávací adresa přímo na serveru by uměla odkaz s kratší platností a kontrolu změny těsně před
zápisem. Cloud Run ale u HTTP/1 přijme požadavek nejvýš 32 MB, celý soubor by tekl přes instanci
a přibyl by veřejný zápisový endpoint, který by v lokálním (stdio) režimu ani nebyl.
