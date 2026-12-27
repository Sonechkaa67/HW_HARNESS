from datetime import date
from html import escape
from textwrap import wrap
import plotly.graph_objects as go
from .quality import STATUSES
from .reading import period_label


def gantt(events):
    fig = go.Figure()
    ids = [e["id"] for e in events]
    days = sorted({e["date"] for e in events} | {e["end_date"] for e in events if e.get("end_date")})
    coords = {d: i for i, d in enumerate(days)}
    labels = []
    for e in events:
        lines = wrap(e["title"], 39)
        labels.append(
            "<br>".join(escape(x) for x in lines[:2])
            + ("…" if len(lines) > 2 else "")
            + "<br><b>"
            + period_label(e)
            + "</b>"
        )
    for status, color in zip(STATUSES, ["#286599", "#A55C17", "#137569", "#7157A4", "#667784"]):
        group = [e for e in events if e["status"] == status]
        if not group:
            continue
        duration = [coords[e.get("end_date") or e["date"]] - coords[e["date"]] for e in group]
        fig.add_bar(
            orientation="h",
            name=status,
            base=[coords[e["date"]] if d else coords[e["date"]] - .22 for e, d in zip(group, duration)],
            x=[d if d else .44 for d in duration],
            y=[e["id"] for e in group],
            width=0.43,
            marker=dict(color=color, opacity=.82, line=dict(color=color, width=0)),
            customdata=[e["id"] for e in group],
            hovertext=[escape(e["title"]) + "<br>" + period_label(e) + "<br>" + status for e in group],
            hovertemplate="%{hovertext}<extra></extra>",
        )
    fig.update_layout(
        height=150 + len(ids) * 53,
        margin=dict(l=8, r=18, t=75, b=12),
        barmode="overlay",
        barcornerradius=7,
        font=dict(size=13),
        clickmode="event+select",
        showlegend=True,
        legend=dict(orientation="h", y=-0.04, font_size=12, entrywidth=0),
        xaxis=dict(
            type="linear",
            range=[-.65, len(days)-.35],
            tickmode="array",
            tickvals=list(range(len(days))),
            ticktext=[date.fromisoformat(d).strftime("%d.%m.%y") for d in days],
            tickangle=-45,
            side="top",

            gridcolor="rgba(120,140,150,0.16)",
            showgrid=True,
        ),
        yaxis=dict(
            type="category",
            categoryorder="array",
            categoryarray=ids,
            tickmode="array",
            tickvals=ids,
            ticktext=labels,
            autorange="reversed",
            automargin=True,
            showgrid=True,
            gridcolor="rgba(120,140,150,0.09)",
            tickfont_size=13,
        ),
    )
    return fig
