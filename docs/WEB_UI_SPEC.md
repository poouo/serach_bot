# Web Admin UI spec (template agent contract)

Everything is server-rendered Jinja2 + one CSS file + one JS file. No CDN, no
frontend framework, must work offline. Visual language borrows from
D:\Forwardx\Forwardx (read client/src/index.css tokens + DashboardLayout.tsx
+ pages/Home.tsx for reference): light theme by default with optional dark
theme, oklch color tokens, subtle gradient background, white cards with 1px
border and soft shadow, 10-14px radii, grouped sidebar navigation, compact
tables, stat cards, pill badges, toasts and modals.

Write scope:
- app/web/templates/*.html
- app/web/static/css/admin.css
- app/web/static/js/admin.js
- scripts/ui_preview.py (dev preview generator, optional but useful)

Do not modify app/web/*.py, app/*.py, tests/*.

## Files

    base.html            shared layout with sidebar/topbar, blocks:
                         title, page_title, page_subtitle, header_actions,
                         content, scripts
    macros.html          icon(name) macro with inline SVGs, badge(), avatar(),
                         empty_state(), pagination(), csrf meta helpers
    login.html           standalone page (no sidebar)
    dashboard.html
    channels.html
    channel_detail.html
    search.html
    discovery.html
    users.html
    settings.html
    logs.html
    backup.html
    account.html
    error.html

## Global context (always available)

app_name, version, current_path, admin_username, csrf_token, bot_active,
crawl_status {active, pending, queued_tasks, crawl_enabled}, nav_badges
{discoveries, channels, users}, now_ts, display_tz. Jinja globals:
fmt_dt(ts, with_year=False) -> "2026-05-14 16:08" in display timezone,
ago(ts) -> "3 分钟前", fmt_count(n) -> "1.8K", fmt_bytes(n) -> "23.4 MB",
fmt_ms(ms) -> "1.2s", media_label(type) -> 中文媒体名.

Templates must not rely on URL reversing; use fixed paths:
/, /channels, /channels/<id>, /search, /discovery, /users, /logs, /settings,
/backup, /account, /login, /logout. JS calls JSON endpoints under /api/admin/*.

## Page contexts

### login.html
error (str|None), next (str|None), app_name, version, csrf_token.
POST /login fields: username, password, csrf_token, next. Split layout:
left product pitch + feature bullets, right login card. Do not expose
bootstrap password/path hints on the public login page.

### dashboard.html
stats: see Repo.dashboard(): channels{total,enabled,ok,error,private,pending,
  paused,notfound}, messages, messages_today, messages_week, users,
  active_users, discoveries, search_today, db_size, due_channels,
  crawl{total,ok,error,running,new_messages,avg_ms}, media[{media_type,c}],
  top_channels[{id,username,title,message_count}], counts{...}
chart_days: [{day:"2026-05-01", count:123}] (14 days)
top_queries: [{query, hits, last_at}]
recent_crawls: [{id,channel_username,started_at,status,status_label,pages,
  messages_new,duration_ms,error}]
recent_messages: [{id,channel_username,channel_title,text,posted_at,media_type,
  msg_id}]
crawl_status, bot_active
Contains: 6 stat cards, line/bar chart (canvas, data JSON in script tag),
media distribution bars, top channels table, recent crawl table, recent
messages feed, quick actions (添加频道 -> /channels, 搜索 -> /search,
抓取状态 pill). Poll /api/admin/dashboard every 15s to refresh stat values.

### channels.html
channels: [{id,username,title,avatar_url,subscribers,status,status_label,enabled,
  priority,interval_seconds,message_count,tags,last_crawl_at,next_crawl_at,
  last_error,source,created_at,busy}]
total,page,pages,per_page,q,status_filter,enabled_filter,sort,stats,
crawl_status, tag_options [str]
Actions (JS, data-action): add channels (modal textarea, tags, interval,
priority, crawl_now checkbox) -> POST /api/admin/channels;
crawl now -> POST /api/admin/channels/<id>/crawl;
toggle enabled -> POST /api/admin/channels/<id>/update {enabled};
delete -> DELETE /api/admin/channels/<id>;
bulk enable/pause/delete -> POST /api/admin/channels/bulk {ids, action}.
Table with checkboxes, channel avatar (fallback letter), status badges,
message/subscriber counts, tags chips, interval, last crawl, row actions.
Filter bar: q, status select (all/pending/ok/error/private/notfound/paused),
enabled select, sort select, tag select. Pagination links preserving query.

### channel_detail.html
channel (same shape as above + description, newest_msg_id, oldest_msg_id,
  error_count, success_count, last_duration_ms, backfill_done, last_error,
  next_crawl_at, source, created_at)
messages: [{id,msg_id,posted_at,text,media_type,views,forwards,url,msg_id}]
total_messages, page, pages
crawl_logs: [{id,started_at,status,pages,messages_new,messages_updated,
  duration_ms,error}]
Actions: crawl now, backfill history (mode=history), re-seed (mode=initial),
  enable/pause, delete channel. Edit form (tags, priority, interval_seconds)
  -> POST /api/admin/channels/<id>/update. Danger zone delete.
Layout: header card with avatar/status/links; info grid; edit card; recent
messages list; crawl history table.

### search.html
q, items (search result items: id,msg_id,posted_at,text,snippet_html (safe),
  channel_username,channel_title,channel_avatar,media_type,media_url,thumb_url,
  link_url,link_title,views,forwards,url,is_pinned)
total,page,pages,per_page,took_ms,sort,channel_filter,media_filter,
errors [str], channels [{username,title}], top_queries.
Search form GET /search with q, channel select, type select (all/photo/video/
document/audio/link), sort select (relevance/newest/oldest). Show syntax help
chips (channel:name, has:photo, after:2026-01-01, -排除词, "精确短语").
Result cards: channel avatar/title + time + snippet_html + media/link badges,
views, "打开原消息" link, "查看频道" link, delete message action
(POST /api/admin/messages/<id>/delete). Empty state and pagination
(?q=&page=). Show took_ms and total.

### discovery.html
items: [{username,title,subscribers,source_username,source_channel_id,
  seen_count,first_seen_at,last_seen_at,status}]
status_filter, counts {new,added,ignored,all}, total,page,pages,q
Approve -> POST /api/admin/discoveries/<username>/approve
Ignore -> POST /api/admin/discoveries/<username>/ignore
Bulk approve -> POST /api/admin/discoveries/bulk {usernames, action}
Cards or table; preview link https://t.me/<username>; badge "已添加".

### users.html
users: [{telegram_id,username,first_name,language,results_per_page,hide_nsfw,
  is_blocked,search_count,created_at,last_seen_at}]
total,page,pages,q,stats {total,active_7d}
Block/unblock -> POST /api/admin/users/<telegram_id>/block {blocked}.
Table with language, page size, searches, last seen, status.

### settings.html
setting_groups: [{key, title, desc, items: [{key,label,type(bool/int/text),
  value,min,max,help}]}]
settings: current raw dict
bot_status: {configured:bool, enabled:bool, running:bool, username:str,
  webhook_url:str, webhook_secret_configured:bool, mode:str, last_error:str, note:str}
mtproto_status: {configured:bool, enabled:bool, source:"auto"|"web"|"mtproto",
  api_id:int, phone:masked, session_configured:bool, connected:bool,
  authorized:bool, account:str, last_error:str}
tokens: [{id,name,prefix,created_at,last_used_at,request_count,enabled}]
server: {version,python,database,data_dir,db_size,base_url,webhook_suggested_url,
  display_tz,uptime,started_at}
crawl_status
Form saves all runtime settings -> POST /api/admin/settings {values:{...}}
Reset -> POST /api/admin/settings/reset. Create token -> POST
/api/admin/tokens {name} returns {token: "tgs_..."} shown once in modal;
delete -> DELETE /api/admin/tokens/<id>.
Sections: 抓取与索引 (setting groups), Telegram Bot, 用户 API (MTProto 用户账号),
API 令牌, 系统信息. Only the active section is rendered server-side via
GET /settings?tab=crawl|bot|mtproto|tokens|system (default crawl). Bot/User API
credentials are saved via their own JSON endpoints and never echoed back; User API
login uses send-code / verify flows.

### logs.html
active_tab ("crawl"|"search"|"audit"), crawl_logs, search_logs, audit_logs,
crawl_summary {total,ok,error,running,new_messages,avg_ms}, status_filter,
pages... Keep it simple: 24h summary cards; crawl table (limit 100); search
table (limit 100); audit table (limit 100). Tabs are links ?tab=search etc.
Clear search logs -> POST /api/admin/logs/search/clear.

### backup.html
db_info {size,counts{channels,messages,users,discoveries},integrity,path}
backups: [{name,size,created_at}]
Actions: create snapshot (POST /api/admin/backup/create -> {download_url}),
download current db (GET /api/admin/backup/download), export channels
(GET /api/admin/export/channels), export messages JSONL
(GET /api/admin/export/messages?limit=10000), import channels textarea ->
POST /api/admin/channels/import (same as add), maintenance buttons:
POST /api/admin/maintenance {action: "optimize"|"rebuild_fts"|"purge_logs"|
"apply_retention"}. Show API docs link /docs and curl example with token.

### account.html
admin: {username, created_at, updated_at, last_login_at}
Form change password (current_password, new_password, confirm_password)
-> POST /account/password (regular form, server redirects with ?ok=1).
Also show login history? not available; show last login.

### error.html
code, message. Standalone centered card with link back to /.

## JS contract (admin.js)

- CSRF: read <meta name="csrf-token">, send X-CSRF-Token on every
  POST/DELETE/PATCH. JSON helper api(path, {method, body}) -> parses JSON,
  throws Error(detail/message), 401 redirects to /login.
- Toast: window.toast(message, type). Modal: data-modal-open / data-modal-close
  attributes; data-confirm prompts.
- Delegated click handler for [data-action] with data-id/data-payload.
  Implement handlers for: channel crawl/backfill/reseed/toggle/delete/bulk,
  discovery approve/ignore/bulk, user block, token delete, message delete,
  copy token, theme toggle, sidebar toggle, logout confirm.
- Theme: localStorage "tgsearch-theme" = light|dark, documentElement
  data-theme; default light. Chart drawing: dashboard canvas from JSON script
  tag, responsive resize, grid lines, area gradient, dark aware.
- Dashboard polling every 15s updates stat values not layout.
- Forms with class "js-api-form" submit via api(), show toast, reload on
  success where appropriate. Runtime settings form collects inputs by name.

## Presentation requirements

- Sidebar: brand block (logo mark + TG Search), groups 概览/内容/系统 with
  uppercase mini labels; nav items with inline SVG icons and active state;
  bottom account card (admin name, logout) + crawl status pill. Collapsible
  on desktop? at minimum mobile off-canvas + hamburger.
- Topbar: page title/subtitle left, right: bot status dot, crawl status,
  quick search box, theme toggle, admin avatar menu.
- Buttons: primary dark, secondary outline, ghost, danger; sizes sm/md.
- Tables: sticky header optional, hover rows, zebra disabled; responsive
  horizontal scroll; mobile cards acceptable for channels/search.
- Badges: status colors ok/error/warn/info/muted; media chips; tag chips.
- Cards: .card with header/body/footer, stat cards with icon in soft tint.
- Empty states with icon + explanation + primary action.
- Loading states for buttons (data-busy) and skeletons not required.
- Login page: full-height gradient with brand, feature bullets, form card.
- All Chinese UI labels; code comments English. Use lang="zh-CN".
- Accessibility: labels for inputs, focus-visible rings, aria-live for toasts.
- No horizontal overflow on 360px width; sidebar drawer works.

## Validation

Write scripts/ui_preview.py that builds a Jinja Environment over
app/web/templates, supplies representative sample context for every page, and
renders each template to data/ui_preview/<page>.html. Run it, fix all Jinja
errors, and keep it as a dev utility. CSS/JS must be referenced with
/static/css/admin.css and /static/js/admin.js. Do not inline huge JS into
templates except the dashboard chart JSON data.
