"""Generates the homelab status page: every service's state, its last 90 days as daily bars, and recent incidents, from Alloy's probes."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from style import *

BB = "ServiceName LIKE 'integrations/blackbox/%' AND Attributes['probe'] != '' AND MetricName = 'probe_success'"
TZ = "Europe/London"
DAYS = 90
# How the page names and groups each probe. Probes not listed show under Other with their probe name
SERVICES = {
    "Home": [("home", "Home Assistant"), ("zima", "Zimaboard (Unraid)"), ("think", "ThinkCentre (Proxmox)"), ("vpn", "VPN tunnel")],
    "Media": [("plex", "Plex"), ("seerr", "Seerr"), ("sonarr", "Sonarr"), ("radarr", "Radarr"), ("lidarr", "Lidarr"), ("prowlarr", "Prowlarr"),
              ("qbit", "qBittorrent"), ("tautulli", "Tautulli"), ("sonobarr", "Sonobarr"), ("slskd", "Soulseek")],
    "Apps": [("photos", "Immich"), ("recipes", "Tandoor"), ("keep", "Karakeep"), ("people", "Monica"), ("geopulse", "GeoPulse"), ("chat", "Fluxer"),
             ("wanderer", "Wanderer"), ("trek", "Trek"), ("lubelogger", "LubeLogger"), ("bonds", "Bonds"), ("dvinyl", "dVinyl"), ("bar", "Bar Assistant"),
             ("barassistant-server", "Bar Assistant API"), ("barassistant-search", "Bar Assistant search"), ("pdf", "Stirling PDF"),
             ("convert", "ConvertX"), ("cyberchef", "CyberChef"), ("website", "Personal website")],
    "Infrastructure": [("grafana", "Grafana"), ("argo", "Argo CD"), ("infisical", "Infisical")],
}
ORDER = list(SERVICES)
GROUP = "multiIf(" + ", ".join(f"probe = '{p}', '{g}'" for g, items in SERVICES.items() for p, _ in items) + ", 'Other')"
NAME = "multiIf(" + ", ".join(f"probe = '{p}', '{n}'" for items in SERVICES.values() for p, n in items) + ", probe)"
RANK = "multiIf(" + ", ".join(f"probe = '{p}', {i}" for i, (p, _) in enumerate(x for items in SERVICES.values() for x in items)) + ", 999)"
GROUP_RANK = "multiIf(" + ", ".join(f"g = '{g}', {i}" for i, g in enumerate(ORDER)) + ", 99)"

# A service's state now, its availability over the window, and one code per day: g up all day, a mostly up, r down a lot, n no data
SERVICES_SQL = (
    f"WITH now_ AS (SELECT Attributes['probe'] AS probe, argMax(Value, TimeUnix) AS up FROM {TABLE} WHERE {BB} AND TimeUnix > now() - INTERVAL 5 MINUTE GROUP BY probe), "
    f"daily AS (SELECT Attributes['probe'] AS probe, toDate(TimeUnix, '{TZ}') AS day, avg(Value) AS a, count() AS n FROM {TABLE} WHERE {BB} "
    f"AND TimeUnix > now() - INTERVAL {DAYS} DAY GROUP BY probe, day), "
    f"grid AS (SELECT p.probe AS probe, d.day AS day FROM now_ AS p CROSS JOIN (SELECT toDate(now(), '{TZ}') - number AS day FROM numbers({DAYS})) AS d) "
    f"SELECT probe, {GROUP} AS g, {NAME} AS name, {RANK} AS rank, any(up) AS up, sumIf(a * n, n > 0) / nullIf(sumIf(n, n > 0), 0) AS availability, "
    f"arrayStringConcat(arrayMap(x -> concat(toString(x.1), '|', x.2, '|', toString(round(x.3, 4))), arraySort(x -> x.1, groupArray((day, "
    f"if(n = 0, 'n', if(a >= 0.999, 'g', if(a >= 0.98, 'a', 'r'))), a)))), ';') AS bars FROM "
    f"(SELECT gr.probe AS probe, gr.day AS day, dl.a AS a, dl.n AS n, p.up AS up FROM grid AS gr "
    f"LEFT JOIN daily AS dl ON dl.probe = gr.probe AND dl.day = gr.day LEFT JOIN now_ AS p ON p.probe = gr.probe) "
    f"GROUP BY probe ORDER BY {GROUP_RANK}, rank, name")

# Outages: runs of probe minutes in which every check failed, two minutes or longer
INCIDENTS_SQL = (
    f"WITH m AS (SELECT Attributes['probe'] AS probe, toStartOfMinute(TimeUnix) AS t, max(Value) AS ok FROM {TABLE} WHERE {BB} "
    f"AND TimeUnix > now() - INTERVAL 30 DAY GROUP BY probe, t), "
    f"r AS (SELECT probe, t, ok, sum(chg) OVER (PARTITION BY probe ORDER BY t ROWS UNBOUNDED PRECEDING) AS run FROM "
    f"(SELECT probe, t, ok, if(ok != lagInFrame(ok, 1, -1) OVER (PARTITION BY probe ORDER BY t ROWS BETWEEN 1 PRECEDING AND CURRENT ROW), 1, 0) AS chg FROM m)) "
    f"SELECT probe, {NAME} AS name, formatDateTime(min(t), '%e %b, %H:%i', '{TZ}') AS started, dateDiff('minute', min(t), max(t)) + 1 AS minutes, "
    f"max(t) >= now() - INTERVAL 3 MINUTE AS ongoing, min(t) AS sort_key FROM r WHERE ok = 0 GROUP BY probe, run HAVING minutes >= 2 "
    f"ORDER BY ongoing DESC, sort_key DESC LIMIT 15")

HELPERS = r"""
const hb = context.handlebars;
const S = (html) => new hb.SafeString(html);
const pct = (v) => (v === null || v === undefined || isNaN(v)) ? '–' : (Number(v) * 100).toFixed(v >= 0.9999 ? 0 : 2) + '%';
hb.registerHelper('pct', pct);
// One small bar per day, oldest first, with the date and availability shown on hover
hb.registerHelper('bars', (s) => S((s || '').split(';').filter(Boolean).map((x) => {
  const [day, code, a] = x.split('|');
  const label = code === 'n' ? 'No data' : pct(Number(a)) + ' up';
  return `<span class="bar ${code}"><span class="tip">${day}<br>${label}</span></span>`;
}).join('')));
// Services grouped in the page's order, and the ones down right now
hb.registerHelper('groups', (rows) => {
  const out = [];
  (rows || []).forEach((r) => {
    let g = out.find((x) => x.name === r.g);
    if (!g) { g = { name: r.g, services: [], downCount: 0 }; out.push(g); }
    g.services.push(r);
    if (r.up === 0) g.downCount += 1;
  });
  return out;
});
// An object rather than a list, because Handlebars' with skips its block for an empty list
hb.registerHelper('downNow', (rows) => { const list = (rows || []).filter((r) => r.up === 0); return { list, count: list.length }; });
hb.registerHelper('duration', (m) => m >= 1440 ? `${Math.floor(m / 1440)} d ${Math.floor((m % 1440) / 60)} h` : m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`);
"""

CONTENT = """<div class="status">
{{#with (downNow data.[0])}}
{{#if count}}<div class="banner bad"><div class="dot"></div><div><div class="headline">{{count}} service{{#if (eq count 1)}}{{else}}s{{/if}} down</div><div class="sub">{{#each list}}{{name}}{{#unless @last}}, {{/unless}}{{/each}}</div></div></div>
{{else}}<div class="banner good"><div class="dot"></div><div><div class="headline">All systems operational</div><div class="sub">Every service answered its last check</div></div></div>{{/if}}
{{/with}}
<div class="legend"><span><span class="bar g"></span> up all day</span><span><span class="bar a"></span> brief outages</span><span><span class="bar r"></span> down for a while</span><span><span class="bar n"></span> no data</span><span class="range">last 90 days</span></div>
{{#each (groups data.[0])}}
<section><div class="group"><span>{{name}}</span><span class="count">{{#if downCount}}{{downCount}} down{{else}}all up{{/if}}</span></div>
{{#each services}}<div class="service"><div class="name"><span class="state {{#if up}}up{{else}}down{{/if}}"></span>{{name}}</div><div class="bars">{{bars bars}}</div><div class="avail">{{pct availability}}</div></div>
{{/each}}</section>
{{/each}}
<section><div class="group"><span>Recent incidents</span><span class="count">last 30 days</span></div>
{{#if data.[1].length}}{{#each data.[1]}}<div class="incident{{#if ongoing}} ongoing{{/if}}"><span class="when">{{started}}</span><span class="what">{{name}}</span><span class="how">{{#if ongoing}}ongoing, {{/if}}{{duration minutes}}</span></div>
{{/each}}{{else}}<div class="incident none">No outages</div>{{/if}}
</section>
</div>"""

STYLES = f"""
.status {{ max-width: 1100px; margin: 0 auto; padding: 8px 4px 24px; font-feature-settings: 'tnum'; }}
.banner {{ display: flex; align-items: center; gap: 16px; padding: 20px 24px; border-radius: 12px; margin-bottom: 18px;
  border: 1px solid rgba(255,255,255,0.08); }}
.banner.good {{ background: linear-gradient(135deg, rgba(12,163,12,0.22), rgba(12,163,12,0.06)); }}
.banner.bad {{ background: linear-gradient(135deg, rgba(208,59,59,0.28), rgba(208,59,59,0.08)); }}
.banner .dot {{ width: 14px; height: 14px; border-radius: 50%; flex: none; }}
.banner.good .dot {{ background: {GOOD}; box-shadow: 0 0 0 6px rgba(12,163,12,0.18); }}
.banner.bad .dot {{ background: {CRITICAL}; box-shadow: 0 0 0 6px rgba(208,59,59,0.22); animation: pulse 1.6s ease-in-out infinite; }}
@keyframes pulse {{ 50% {{ box-shadow: 0 0 0 11px rgba(208,59,59,0.05); }} }}
.headline {{ font-size: 22px; font-weight: 600; color: #f0efec; }}
.sub {{ color: #c3c2b7; margin-top: 2px; }}
.legend {{ display: flex; flex-wrap: wrap; gap: 16px; color: {MUTED}; font-size: 12px; margin: 0 2px 10px; align-items: center; }}
.legend .bar {{ display: inline-block; vertical-align: middle; margin-right: 4px; }}
.legend .range {{ margin-left: auto; }}
section {{ background: rgba(255,255,255,0.025); border: 1px solid rgba(255,255,255,0.06); border-radius: 12px; padding: 6px 16px 10px; margin-bottom: 14px; }}
.group {{ display: flex; justify-content: space-between; padding: 10px 0 8px; font-weight: 600; color: #f0efec; border-bottom: 1px solid rgba(255,255,255,0.06); margin-bottom: 4px; }}
.group .count {{ font-weight: 400; color: {MUTED}; font-size: 12px; }}
.service {{ display: grid; grid-template-columns: 220px 1fr 72px; align-items: center; gap: 14px; padding: 7px 0; }}
.service + .service {{ border-top: 1px solid rgba(255,255,255,0.03); }}
.name {{ display: flex; align-items: center; gap: 10px; color: #e6e5e0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
.state {{ width: 9px; height: 9px; border-radius: 50%; flex: none; }}
.state.up {{ background: {GOOD}; }}
.state.down {{ background: {CRITICAL}; box-shadow: 0 0 0 4px rgba(208,59,59,0.2); }}
.bars {{ display: flex; gap: 2px; height: 26px; align-items: stretch; }}
.bar {{ flex: 1; min-width: 2px; height: 26px; border-radius: 2px; position: relative; display: block; transition: transform .12s ease, filter .12s ease; }}
.legend .bar {{ width: 8px; height: 14px; flex: none; }}
.bar.g {{ background: {GOOD}; }}
.bar.a {{ background: {WARNING}; }}
.bar.r {{ background: {CRITICAL}; }}
.bar.n {{ background: #2c2c2a; }}
.bars .bar:hover {{ transform: scaleY(1.15); filter: brightness(1.25); z-index: 2; }}
.tip {{ display: none; position: absolute; bottom: 34px; left: 50%; transform: translateX(-50%); white-space: nowrap; background: #0d0d0d;
  color: #f0efec; border: 1px solid rgba(255,255,255,0.12); padding: 6px 9px; border-radius: 6px; font-size: 12px; line-height: 1.4; z-index: 5; }}
.bar:hover .tip {{ display: block; }}
.avail {{ text-align: right; color: #c3c2b7; }}
.incident {{ display: grid; grid-template-columns: 140px 1fr auto; gap: 14px; padding: 8px 0; color: #e6e5e0; }}
.incident + .incident {{ border-top: 1px solid rgba(255,255,255,0.03); }}
.incident .when, .incident .how {{ color: {MUTED}; }}
.incident.ongoing .what::before {{ content: ''; display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: {CRITICAL}; margin-right: 8px; }}
.incident.none {{ display: block; color: {MUTED}; }}
"""

b = Builder()
business_text(b, "", [named(SERVICES_SQL, "services"), named(INCIDENTS_SQL, "incidents")], CONTENT, STYLES, 0, 0, 24, 48, helpers=HELPERS,
              empty="No probe data yet")
d = dashboard("services-status", "Services / Status", "Every service's state, its last 90 days and recent incidents, like a public status page",
              ["services", "status", "clickhouse"], [var_ds()], b.panels, time_from="now-24h")
d["timepicker"] = {"hidden": True}
write(d)
