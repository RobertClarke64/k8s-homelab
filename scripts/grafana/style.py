"""Shared visual style for the newer dashboards: a colour-blind-checked palette for Grafana's dark theme and panel helpers.

The categorical colours are the dark steps of the dataviz reference palette, validated against Grafana's panel surface
(#181b1f) with validate_palette.js: every adjacent pair clears the CVD and normal-vision floors, and so do slots 1-3 in
any pairing. Status colours are reserved for meaning (good, warning, serious, critical) and never used for a series.
"""
from dashlib import *

SERIES = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#0ca30c", "#9085e9", "#e66767"]
GOOD, WARNING, SERIOUS, CRITICAL = "#0ca30c", "#fab219", "#ec835a", "#d03b3b"
MUTED = "#898781"
# Single-hue blue ramp, light to dark, for magnitudes. On the dark theme the lightest step means the most
BLUE = ["#184f95", "#1c5cab", "#256abf", "#2a78d6", "#3987e5", "#5598e7", "#6da7ec", "#86b6ef", "#9ec5f4"]

def steps(*s):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for v, c in s]}

def fixed(color):
    return {"mode": "fixed", "fixedColor": color}

def by_name(name, *props):
    return {"matcher": {"id": "byName", "options": name}, "properties": list(props)}

def colour_series(names):
    """Pin each named series to its palette slot, so colours follow the entity, not its rank in a query."""
    return [by_name(n, {"id": "color", "value": fixed(SERIES[i % len(SERIES)])}) for i, n in enumerate(names)]

def status_steps(warn, crit, higher_is_worse=True):
    if higher_is_worse:
        return steps((None, GOOD), (warn, WARNING), (crit, CRITICAL))
    return steps((None, CRITICAL), (crit, WARNING), (warn, GOOD))

def blue_steps(top):
    """Thresholds spreading the blue ramp evenly from 0 to top."""
    n = len(BLUE)
    return steps(*[(None if i == 0 else top * i / (n - 1), c) for i, c in enumerate(BLUE)])

def hero(b, title, sql, unit, x, y, w=4, h=4, colour=None, thresholds=None, desc="", decimals=None, spark=False, mappings=None, background=False):
    """A headline number. Status tiles get a solid background; neutral ones a coloured number with an optional sparkline."""
    defaults = {"unit": unit, "color": fixed(colour) if colour else {"mode": "thresholds"},
                "thresholds": thresholds or steps((None, colour or SERIES[0]))}
    if decimals is not None:
        defaults["decimals"] = decimals
    if mappings:
        defaults["mappings"] = mappings
    b.panels.append({
        "id": b.nid(), "type": "stat", "title": title, "description": desc, "datasource": DS, "interval": "5m",
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(sql, 0 if spark else 1)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}, "justifyMode": "center",
                    "colorMode": "background_solid" if background else "value", "graphMode": "area" if spark else "none",
                    "textMode": "value", "wideLayout": True, "showPercentChange": False}})

def line(b, title, sql, unit, x, y, w=12, h=8, names=None, desc="", interval="5m", fill=12, legend=("mean", "max"), decimals=None, overrides=None):
    """Thin 2px lines with a faint gradient fill."""
    b.panels.append({
        "id": b.nid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS, "interval": interval,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(sql)],
        "fieldConfig": {"defaults": {"unit": unit, "displayName": "${__field.labels.g}", "color": {"mode": "palette-classic"},
                                     **({"decimals": decimals} if decimals is not None else {}),
                                     "custom": {"drawStyle": "line", "lineWidth": 2, "lineInterpolation": "smooth", "fillOpacity": fill,
                                                "gradientMode": "opacity", "showPoints": "never", "spanNulls": 600000,
                                                "axisBorderShow": False, "axisSoftMin": 0}},
                        "overrides": (colour_series(names) if names else []) + (overrides or [])},
        "options": {"legend": {"displayMode": "list", "placement": "bottom", "calcs": list(legend), "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}}})

def bars(b, title, sql, unit, x, y, w=12, h=8, names=None, desc="", interval="1h", stack=True, legend=("sum",), overrides=None):
    """Stacked bars with a gap between them, so adjacent fills don't merge."""
    b.panels.append({
        "id": b.nid(), "type": "timeseries", "title": title, "description": desc, "datasource": DS, "interval": interval,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(sql)],
        "fieldConfig": {"defaults": {"unit": unit, "displayName": "${__field.labels.g}", "color": {"mode": "palette-classic"}, "min": 0,
                                     "custom": {"drawStyle": "bars", "barAlignment": 0, "barWidthFactor": 0.8, "lineWidth": 0, "fillOpacity": 90,
                                                "gradientMode": "none", "showPoints": "never", "axisBorderShow": False,
                                                "stacking": {"mode": "normal" if stack else "none", "group": "A"}}},
                        "overrides": (colour_series(names) if names else []) + (overrides or [])},
        "options": {"legend": {"displayMode": "list", "placement": "bottom", "calcs": list(legend), "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}}})

def strip(b, title, sql, x, y, w=24, h=10, thresholds=None, mappings=None, desc="", interval="5m", unit=None, legend=False, row_height=0.85):
    """A state timeline: one row per series. Status strips use good/critical; magnitude strips the blue ramp."""
    defaults = {"displayName": "${__field.labels.g}", "color": {"mode": "thresholds"},
                "thresholds": thresholds or steps((None, CRITICAL), (1, GOOD)), "custom": {"fillOpacity": 85, "lineWidth": 0}}
    if mappings:
        defaults["mappings"] = mappings
    if unit:
        defaults["unit"] = unit
    b.panels.append({
        "id": b.nid(), "type": "state-timeline", "title": title, "description": desc, "datasource": DS, "interval": interval,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": [target(sql)],
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"showValue": "never", "mergeValues": True, "rowHeight": row_height, "alignValue": "left",
                    "legend": {"showLegend": legend, "displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "single"}}})

def heat_cells(props_unit=None, top=None):
    """Table cell overrides that colour a numeric column on the blue ramp."""
    p = [{"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}}, {"id": "color", "value": {"mode": "thresholds"}}]
    if top is not None:
        p.append({"id": "thresholds", "value": blue_steps(top)})
    if props_unit:
        p.append({"id": "unit", "value": props_unit})
    return p

def gauge_cell(unit, lo, hi, thresholds):
    return [{"id": "unit", "value": unit}, {"id": "min", "value": lo}, {"id": "max", "value": hi},
            {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "lcd", "valueDisplayMode": "text"}},
            {"id": "color", "value": {"mode": "thresholds"}}, {"id": "thresholds", "value": thresholds}]

def status_cell(mapping):
    """Background-coloured cell from a value mapping of text -> (label, colour)."""
    return [{"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}},
            {"id": "mappings", "value": [{"type": "value", "options": {k: {"text": t, "color": c} for k, (t, c) in mapping.items()}}]}]

def business_text(b, title, targets, content, styles, x, y, w, h, helpers="", after_render="", mode="data", desc="", empty="No data", transparent=True):
    """A Business Text panel: query results rendered through a Handlebars template into HTML, styled with CSS.

    Grafana sanitises the HTML: class and style attributes survive, script, SVG and title attributes don't, so tooltips
    are hidden children shown on hover. The CSS in styles isn't sanitised. Markdown wrapping is off so indented HTML
    isn't read as code blocks. In data mode the template sees every query, as data.[0], data.[1] and so on.
    """
    b.panels.append({
        "id": b.nid(), "type": "marcusolsson-dynamictext-panel", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": targets, "transparent": transparent,
        "options": {"renderMode": mode, "content": content, "defaultContent": empty, "styles": styles, "helpers": helpers,
                    "afterRender": after_render, "wrap": False, "editors": ["styles", "helpers"], "editor": {"format": "auto", "language": "html"},
                    "externalStyles": [], "contentPartials": []}})

def named(sql, ref):
    t = target(sql, 1)
    t["refId"] = ref
    return t
