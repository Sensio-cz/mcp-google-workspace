# Changelog

Všechny podstatné změny v projektu mcp-google-workspace.

Formát: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), verzování: [Semantic Versioning](https://semver.org/).

## [0.11.3] - 31. 12. 2026

### Opraveno
- **GET na `/mcp` už neotevírá SSE proud, který visí do timeoutu.** Server běží bezstavově, přesto SDK na GET
  otevřelo samostatný proud pro zprávy od serveru. Do něj server bez relace nikdy nic nepošle, takže proud
  visel bez dat, dokud ho neukončil klient nebo timeout Cloud Runu (300 s). Při účtování podle požadavků
  může takový požadavek držet účtovaný čas instance; dopad na produkční náklady a chování claude.ai
  se ověří po nasazení.
  - Přihlášený GET teď hned dostane `405 Method Not Allowed` (`Allow: POST`), jak dovoluje specifikace
    streamable HTTP. Před tím proběhnou stejné kontroly jako v SDK: Host/Origin (je-li ochrana zapnutá)
    a verze protokolu (nepodporovaná = 400).
  - GET bez tokenu nebo s neplatným tokenem dál vrací 401, přihlašování ani POST se nemění.
  - Test `tests/test_get_bez_proudu.py`.

## [0.11.2] - 25. 12. 2026

### Změněno
- **Popisy čtyř mazacích nástrojů říkají, co se stane s daty.** Dosud v nich stálo jen „smaž“, takže klient
  nepoznal, co jde vrátit. Chování ani vstupy nástrojů se nemění.
  - `delete_gmail_draft`: maže natrvalo, mimo koš.
  - `sheets_delete_sheet` a `sheets_clear_range`: nástroj nemá vlastní koš ani zpět. Nápověda Googlu popisuje
    obnovu starší verze celého souboru, o smazaných listech a vymazaných buňkách se ale nezmiňuje.
    `sheets_clear_range` maže jen hodnoty, formátování zůstává.
  - `calendar_delete_event`: s obnovou se nedá počítat. Koš na 30 dní popisuje jen nápověda aplikace Kalendář,
    pro smazání přes API ho dokumentace nepotvrzuje. Neříká ani, co přes API udělá smazání opakované události.

## [0.11.1] - 25. 12. 2026

### Opraveno
- **`drive_delete_file` už nemaže natrvalo, přesouvá do koše.** Volal `files().delete`, které koš obchází,
  a popis nástroje na to neupozorňoval (dokumentace naopak tvrdila, že jde do koše). Zkušební soubor se
  tak ztratil bez možnosti obnovy.
  - Název nástroje, vstup `file_id` i `success` v odpovědi zůstávají. Nově vrací `id`, `name`, `mimeType`,
    `trashed`, `changed` a `message`.
  - Kdo přesunout nesmí, dostane srozumitelnou chybu (`error: true`, `success: false`) místo výjimky.
    Do koše smí v Mém disku jen vlastník, na sdíleném disku Správce obsahu nebo Správce disku.
  - Celý Můj disk ani sdílený disk nástroj odmítne; Drive u kořene hlásí `canTrash: true`.
  - Trvalé mazání server nenabízí. Test `tests/test_mazani_do_kose.py`.

## [0.11.0] - 24. 12. 2026

### Přidáno
- **`drive_create_upload_link`**, **`drive_create_update_link`** a **`drive_check_upload`** - nahrání
  nového souboru nebo přepis existujícího bez posílání obsahu v parametru nástroje. Nástroj založí na
  Drive nahrávací relaci (resumable upload) a vrátí jednorázový odkaz, soubor na něj klient pošle
  sám (`curl -T`). Agent dosud spolehlivě nenahrál ani PDF o velikosti 1,2 MB.
  - Odkaz je svázaný s jedním souborem, velikostí a typem. Je to tajemství, server ho neloguje.
  - Přepis má stejné pojistky jako `drive_update_file_content` a navíc kontrolu `canModifyContent`.
    Platí k vydání odkazu; cizí změnu před nahráním Google nezastaví, `drive_check_upload` ji pozná
    podle počtu verzí.
  - Stačí stávající rozsah `auth/drive`. Měření a návod: `docs/velke-soubory.md`.
  - Nová přímá závislost `google-auth-httplib2` (dosud jen přes `google-api-python-client`).
    Test `tests/test_velke_soubory.py`.

## [0.10.0] - 21. 12. 2026

### Přidáno
- **`docs_append_content`** a **`docs_insert_content`** - cílený zápis do existujícího Google
  dokumentu přes Docs API (`documents.batchUpdate`). Dosud šlo dokument jen celý přepsat
  (`drive_update_file_content`), čímž se ztrácely obrázky, návrhy a kotvy komentářů.
  - Vstup markdown nebo prostý text; nic se nezahazuje tiše (`notes`, nebo chyba před zápisem).
  - Vkládá se před/za celý odstavec s kotvou. Kotva, která chybí nebo je v dokumentu víckrát,
    znamená, že se nic nezapíše.
  - Zápis nese `requiredRevisionId`, ne `targetRevisionId`: indexy i jedinečnost kotvy platí jen
    pro přečtenou verzi, target by zápis sloučil s cizí změnou a obsah by mohl skončit jinde.
  - Tabulky jdou druhým zápisem (Google nedovolí tabulku založit a naplnit v jednom `batchUpdate`).
    Když dokument mezi zápisy někdo změní, nástroj tabulky nenaplní a vrátí `partial`.
  - Dokument s více kartami: append chce `tab_id`, insert hledá ve všech kartách.
  - Stačí stávající rozsah `auth/drive`, nové přihlášení není potřeba. V Google Cloud projektu musí
    být zapnuté **Google Docs API**; když není, nástroj to řekne a dá odkaz na zapnutí.
  - Nová přímá závislost `markdown-it-py` (dosud v prostředí jen přes `mcp[cli]`).
    Test `tests/test_zapis_do_dokumentu.py`.

## [0.9.0] - 7. 12. 2026

Verze 0.9.0: řada 0.6.x je obsazená větví `agent/rezim-vratneho` (zatím mimo `master`), PR byl
chystaný jako 0.7.0 a do `master` šel až po 0.8.0 (Google Meet).

### Přidáno
- **`drive_move_file`** - přesun souboru nebo složky na Drive do jiné složky přes
  `files().update` s `addParents`/`removeParents` a `supportsAllDrives=True`. Nic se
  nekopíruje, ID i odkaz zůstávají. Konektor Google Drive na claude.ai přesun souboru,
  který sám nezaložil, odmítá kvůli rozsahu oprávnění (7. 12. 2026); tady stačí stávající
  rozsah `auth/drive`, nové přihlášení není potřeba.
  - Bez `remove_from_parent_id` se soubor odebere ze všech současných složek (běžný přesun).
    Drive API v3 dovolí jen jednoho rodiče, proto zápis, po kterém by kromě cíle zůstal jiný
    rodič, nástroj odmítne (`remove_from_parent_id` má smysl jen u starších souborů s víc rodiči).
  - Alias `root` se přeloží na skutečné ID Mého disku.
  - Srozumitelné chyby místo holé výjimky: složka z Mého disku na sdílený disk
    (`teamDrivesFolderMoveInNotSupported`) a soubor, který patří někomu jinému (`cannotAddParent`,
    `insufficientFilePermissions`, `fileOwnerNotMemberOfWriterDomain`; poradí zkratku).
  - S rodičem se mění zděděná oprávnění, popis nástroje na to upozorňuje.
  - Vrací `id`, `name`, nové `parents`, `webViewLink`, `previous_parents` a `changed`.
    Test `tests/test_presun_souboru.py`.

## [0.8.0] - 7. 12. 2026

### Přidáno
- **Google Meet v pozvánce**: `calendar_create_event` a `calendar_patch_event` mají parametr
  `add_google_meet` (výchozí `False`). S `True` pošlou `conferenceData.createRequest`
  (`hangoutsMeet`, nové `requestId` pro každou žádost) spolu s `conferenceDataVersion=1`
  a vrátí `meet_link` a `meet_status` (`success`, nebo `pending`, když Google Meet ještě
  dokončuje). Dosud Stuart pozvánky zakládal bez Meetu a lidé ho doplňovali ručně
  (prosinec 2026). `calendar_patch_event` nově posílá
  `conferenceDataVersion=1` i tehdy, když `patches` samo nese `conferenceData`; dřív ho
  Google tiše zahodil. `add_google_meet=True` spolu s vlastním `conferenceData` v `patches`
  skončí chybou `conflicting_conference_data` a nic se nepošle. `calendar_list_events` vrací u události `meet_link` (jen u Google Meetu, odkaz
  jiné videoslužby ne). Stačí stávající
  scope `calendar.events`, nové přihlášení není potřeba (kdo se přihlásil před 0.3.2, ten
  ho potřebuje kvůli kalendáři vůbec). Test `tests/test_google_meet_v_pozvance.py`.

## [0.5.0] - 11. 11. 2026

### Přidáno
- **`drive_create_comment`** a **`drive_list_comments`** - komentáře k souboru na Drive přes
  `comments().create` a `comments().list`. Dosud šlo Doc jen přečíst nebo celý přepsat,
  připomínky k dokumentu šlo dát jen ručně (11. 11. 2026, podklad NetWalking Pro 2027).
  Google komentář založený přes API v Docs nepřipne ke zvýrazněnému textu, proto se citát
  (`quoted_text`) vloží na začátek textu komentáře. Prázdný komentář končí chybou. Stačí
  stávající rozsah `auth/drive`, nové přihlášení není potřeba. Test `tests/test_komentare_dokumentu.py`.

## [0.4.0] - 15. 10. 2026

### Přidáno
- **`drive_update_file_content`** - přepis obsahu existujícího souboru na Drive přes
  `files().update` s media uploadem. ID souboru i odkaz zůstávají; u Google dokumentu
  Drive nahrané HTML nebo text převede a nahradí celý dokument, předchozí obsah zůstane
  v historii verzí. Dosud šlo obsah jen nahrát jako nový soubor (`drive_upload_file`),
  takže každá úprava Google dokumentu znamenala nový soubor a nový odkaz (15. 10. 2026,
  nájemní smlouva MyCello). Složku odmítne, prázdný obsah a neznámé `encoding` končí chybou.

## [0.3.3] - 10. 10. 2026

### Opraveno
- **Po 0.3.2 přestala fungovat všechna starší přihlášení** (`invalid_scope: Bad Request` při
  obnově Google tokenu, změřeno na konektoru `mycello-podpora` 10. 10. 2026 11:20). Příčina:
  `google_credentials_z_tokenu` dávalo do `Credentials` celý seznam `GOOGLE_SCOPES`, google-auth
  ho při obnově posílá jako `scope=` a Google odmítne, když původní souhlas ten rozsah nemá.
  Teď `scopes=None`: obnovený token nese rozsah původního souhlasu, chybějící scope se projeví
  až 403 u konkrétního nástroje (a vyřeší nové přihlášení). Test `tests/test_obnova_bez_scope.py`.

## [0.3.2] - 10. 10. 2026

### Opraveno
- **Nástroje `calendar_*` vracely 403 „Request had insufficient authentication scopes“** pro
  každého uživatele přihlášeného přes server: přihlašovací flow žádalo jen Gmail, Drive a
  Sheets, kalendářový scope chyběl (README to od 23. 9. přiznávalo). Přidán
  `https://www.googleapis.com/auth/calendar.events` (služba volá jen `events().*`; místnosti
  jdou dál přes DwD Directory scope). Změřeno 10. 10. 2026 na produkci účtem jan.tobolik@sensio.cz
  (403 před změnou i po novém přihlášení). **Po nasazení se musí každý uživatel přihlásit
  znovu** (`/mcp` → Authenticate), aby token nový scope nesl.

## [0.3.1] - 26. 9. 2026

### Opraveno
- **Nástroje po hodině přestaly fungovat s hláškou „Tenhle MCP token nenese Google přístup“**,
  i když konektor svítil jako připojený. Ve stavovém režimu streamable HTTP viděly nástroje
  token z prvního požadavku relace, ne z aktuálního. Po hodinové obnově tokenu tak četly
  propadlý token. Server teď běží bezstavově (`stateless_http=True`). Změřeno 26. 9. 2026
  na produkci (dvakrát) i reprodukcí; test `tests/test_token_aktualniho_pozadavku.py`.
- **Podpis jiného uživatele v odeslaných mailech.** Podpis se cachoval pod jedním klíčem
  pro celý server; teď se čte pro přihlášeného uživatele při každém odeslání.
- **Místnosti z Directory jiného uživatele.** Cache místností (`calendar_list_rooms`,
  auto-attach místnosti) byla pod pevným klíčem pro všechny; teď je klíčovaná e-mailem
  přihlášeného uživatele. Nález revize 26. 9. 2026.

### Přidáno
- `gmail_reply_to_email` má volitelný parametr `to`: odpověď zůstane ve vlákně, ale jde
  na zadanou adresu. Pro maily z webových formulářů, kde je odesílatelem formulář.
  Neplatná adresa (víc adres, zalomení řádku) vrátí chybu místo konceptu bez adresáta;
  s `reply_all` se zadaná adresa nezdvojí v kopii.

## [0.3.0] - 29. 4. 2026

### Přidáno
- **Google Calendar tools** (closes #1):
  - `calendar_list_events` - výpis událostí v okně času
  - `calendar_create_event` - vytvoření události s podporou welcome-board konvencí (Welcome:/Company:/Photo:/Sound:/Greeting:/Background: tagy v description, auto-attach Workspace room resource via Directory API)
  - `calendar_patch_event` - partial update události
  - `calendar_delete_event` - smazání s multi-calendar fallback (priorita požadovaný → fallback_calendars; 204/410 = úspěch, 404 ze všech = úspěch „už nikde nejsou", jiná chyba = error)
  - `calendar_list_rooms` - výpis Workspace Room Resources (cache 24h)
  - `calendar_find_room_email` - lookup mistnosti podle name match
- `mcp_google_workspace/services/calendar.py` - business logika portovaná z welcome-board-sensio/backend/lib/calendar.php (parse welcome tagů, normalize, multi-calendar delete, room cache)
- `mcp_google_workspace/tools/calendar.py` - tool registrace přes @mcp.tool()

### DwD scopes potřebné navíc
- `https://www.googleapis.com/auth/calendar.events` (existující v Sensio MCP DwD)
- `https://www.googleapis.com/auth/admin.directory.resource.calendar.readonly` (existující, pro auto-attach místností)

Bez druhého scope `auto_attach_room=True` graceful no-op (event vznikne bez room resource).

### Související
- Issue #1 (mcp-google-workspace): Add Calendar tools - CLOSED
- Issue Sensio-os#70 (Phase 2 master): blokátor odstraněn

## [0.2.10] - 21. 3. 2026, 00:30

### Přidáno
- Admin odkazy v `/status/users` (GitHub, Cloud Build, Cloud Run, Logs, OAuth)

## [0.2.9] - 21. 3. 2026, 00:20

### Opraveno
- Odstranění admin odkazů (GitHub, Cloud Run) z veřejné status stránky

## [0.2.8] - 21. 3. 2026, 00:15

### Opraveno
- HTMLResponse import error na `/status/users` (UnboundLocalError)

## [0.2.7] - 21. 3. 2026, 00:10

### Opraveno
- Bezpečná 403 stránka bez nápovědy pro útočníka (žádný hint na `?key=`)

## [0.2.6] - 20. 3. 2026, 23:30

### Přidáno
- `/status/users` - admin stránka se statistikami uživatelů (chráněno API klíčem)
- Denní historie tool callů per uživatel
- Tracking: počet tool callů, chyb, první/poslední přístup per uživatel
- Persistované statistiky v `mcp-stats.json`

## [0.2.2] - 20. 3. 2026, 22:30

### Přidáno
- Logování: [AUTH] přihlášení uživatele (email), [TOOL] volání tools (email)
- Logy viditelné v Cloud Run Logs Explorer

## [0.2.1] - 20. 3. 2026, 22:15

### Přidáno
- CHANGELOG.md, CLAUDE.md, PR šablona
- Release status systém (alpha → beta → rc → stable)
- Aktualizovaný README s kompletním seznamem tools

## [0.2.0] - 20. 3. 2026, 19:30

### Přidáno
- Multi-user OAuth autentizace (Google proxy pro claude.ai)
- Cloud Run deployment s auto-build z GitHubu
- Gmail tools: `gmail_mark_as_read`, `gmail_mark_as_unread`, `gmail_archive`, `gmail_star`, `gmail_unstar`, `gmail_add_label`, `gmail_remove_label`, `gmail_trash`
- Status stránka na root URL (verze, počet tools, odkazy)
- Lokální auto OAuth flow (otevře prohlížeč při prvním použití)
- GDPR pravidlo v SOUL.md (Sensio OS)
- OAuth success stránka v Sensio vizuálu

### Opraveno
- Reply bug: diakritika v To header (lowercase "to" vs "To")
- Automatický Gmail podpis v draftech

### Odstraněno
- `gmail_bulk_delete_messages` - mazal natrvalo, bezpečnostní riziko

## [0.1.0] - 20. 3. 2026, 17:00

### Přidáno
- Gmail tools: query, read, draft, reply, send, attachment
- Google Drive tools: search, read, upload, create folder, delete, shared drives
- Google Sheets tools: create, read, write, append, clear, add/delete sheet
- Auto OAuth flow s PKCE (otevře prohlížeč, uloží token)
- Oprava reply bugu z google-workspace-mcp (diakritika v hlavičkách)
- Automatický Gmail podpis
- Dockerfile pro Cloud Run
