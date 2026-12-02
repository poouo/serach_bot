# Project interfaces (shared contract)

Target: E:\tg_search_bot. Python 3.13 local dev, Python 3.12 in Docker. Use the local virtualenv at .venv.

## Layout

    app/
      config.py          # Settings (env) + RuntimeSettings (DB-backed tunables)
      db.py              # SQLite Database: schema, WAL, FTS5, query helpers
      search.py          # tokenizer, query parser, SearchService
      repositories.py    # data access used by web/bot/crawler (owned by lead)
      crawler/
        models.py        # ParsedMessage / ParsedChannel / FetchPage (owned by lead)
        parser.py        # parse_channel_page() (crawler agent)
        client.py        # TelegramPreviewClient (crawler agent)
        service.py       # scheduler + persistence (owned by lead)
      bot/               # Telegram bot (bot agent)
      web/               # admin panel + REST API (lead + web agent)
      main.py            # application wiring (lead)
    tests/

## Foundation contracts

app.config.load_settings() -> Settings with fields: data_dir, db_path, bot_token,
crawl_* tunables, display_tz, admin_username, admin_password, secret_key.

app.config.RuntimeSettings(db): get/get_int/get_bool/get_words/all/update.

app.db.Database(path): init(), query(sql, params)->list[dict], query_one, scalar,
execute, insert, transaction() (write transaction), fts_available, backup_to,
rebuild_fts, table_counts.

app.search.SearchService(db, runtime, display_tz=...).search(query, page=1,
per_page=20, sort=None, channel=None, media=None, source='web', user_id=None,
hide_nsfw=False) -> dict with items/total/page/pages/took_ms. Items contain
message columns + channel_username/channel_title/snippet_html/url.
Also tokenize_for_index(text), parse_query(raw), make_snippet(text, terms).

## Crawler contract

parser.parse_channel_page(html: str, username: str) -> ParsedChannel
client.TelegramPreviewClient(user_agent=..., proxy=..., timeout=..., retries=...)
    async fetch_channel_page(username, before=None) -> FetchPage
    async aclose()

Crawl persistence expects ParsedMessage fields exactly as in models.py.
