"""The radar e-mail: sober, dense, readable on a phone."""
from __future__ import annotations

import datetime as dt
import html
import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from . import names
from .analysis import Find
from .config import Config
from .names import n
from .partner import search_url

log = logging.getLogger(__name__)
SERIF = "Georgia,'Times New Roman',serif"
SANS = "-apple-system,'Segoe UI',Helvetica,Arial,sans-serif"
INK, MUTED, LINE, ACCENT, HOT = "#14213d", "#5c6475", "#e6e8ee", "#0b2f7a", "#b4232c"
CABIN = {"premium": "Premium", "business": "Business", "first": "La Première"}
SECTIONS = [("anomaly", "Anomalies", "Très en dessous du prix habituel de la ligne et du prix normal pour la distance."),
            ("promo", "Promos probables", "Des dates bien moins chères qu'hier sur toute une ligne."),
            ("fresh", "Places qui viennent d'ouvrir", "Pas disponibles au scan précédent, au prix bas de la ligne.")]
MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
DAYS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]


def _e(x: str) -> str:
    return html.escape(str(x), quote=False)


def way(cfg: Config, f: Find) -> str:
    a, b = cfg.city_name(f.euro), cfg.city_name(f.far)
    return f"{a} → {b}" if f.out else f"{b} → {a}"


def facts(cfg: Config, f: Find, mile_cents: float) -> list[str]:
    """The few lines under the title (shared by the HTML and the text version)."""
    lines = []
    if f.kind == "anomaly":
        lines.append(f"d'habitude ~{n(round(f.median / 500) * 500)} sur cette ligne · ~{n(round(f.model / 500) * 500)} "
                     f"pour {n(round(f.km / 100) * 100)} km" + (f" · {f.n_floor} j sur {f.n_days} à ce prix"
                                                                 if f.n_days >= 15 else ""))
    else:
        lines.append(f"d'habitude ~{n(round(f.median / 500) * 500)} sur cette ligne")
    seats = f" · jusqu'à {f.seats} places" if f.seats else ""
    lines.append(("Aller : " if f.back else "") + f"{names.date_list(f.dates, 8)}{seats}")
    if f.back:
        b = f.back
        lines.append(f"Retour : {names.date_list(b.dates, 8)}" +
                     (f" · {n(b.miles)} miles + {n(b.taxes)} €" if (b.miles, b.taxes) != (f.miles, f.taxes) else ""))
    if f.others:
        lines.append("Aussi depuis " + ", ".join(f"{cfg.city_name(c)} ({n(m)} + {n(t)} €)" for c, m, t in f.others))
    if f.cash:
        v = 100 * (f.cash - f.taxes) / f.miles
        lines.append(f"En cash ce jour-là ~{n(f.cash)} € → 1 mile = {v:.1f} c€ ({v / mile_cents:.1f}× ton coût)"
                     .replace(".", ","))
    return lines


def render(cfg: Config, finds: dict[str, list[Find]], now: dt.datetime, mile_cents: float,
           weekly: list[dict] | None = None) -> tuple[str, str]:
    cabins = cfg.raw.get("radar", {}).get("cabins", ["business", "premium"])
    today = f"{DAYS[now.weekday()]} {now.day} {MONTHS[now.month - 1]}"
    total = {k: len(v) for k, v in finds.items()}
    words = {"anomaly": ("anomalie", "anomalies"), "promo": ("promo probable", "promos probables"),
             "fresh": ("place qui vient d'ouvrir", "places qui viennent d'ouvrir")}
    summary = " · ".join(f"{total[k]} {words[k][total[k] > 1]}" for k, _, _ in SECTIONS if total.get(k)) \
        or "Le meilleur de la semaine"
    blocks, text = [], [f"Radar premium Flying Blue — {today}", summary, ""]
    for kind, title, sub in SECTIONS:
        items = finds.get(kind) or []
        if not items:
            continue
        blocks.append(f'<tr><td style="padding:28px 0 4px;font-family:{SANS};font-size:11px;letter-spacing:.14em;'
                      f'text-transform:uppercase;color:{ACCENT};font-weight:700">{_e(title)}</td></tr>'
                      f'<tr><td style="padding:0 0 10px;font-family:{SANS};font-size:12px;color:{MUTED}">{_e(sub)}</td></tr>')
        text += [title.upper(), ""]
        for f in items:
            airline = names.airlines(f.airlines) + (" · direct" if f.direct else "")
            head = f"{way(cfg, f).replace(' → ', ' ⇄ ') if f.back else way(cfg, f)} · {CABIN.get(f.cabin, f.cabin)}"
            price = f"{n(f.miles)} miles + {n(f.taxes)} €" + (" l'aller" if f.back else "")
            link = search_url(f.o_ap, f.d_ap, f.best_date or f.dates[0], f.cabin)
            rows = "".join(f'<div style="font-family:{SANS};font-size:13px;color:{MUTED};line-height:1.5;margin-top:3px">'
                           f'{_e(x)}</div>' for x in facts(cfg, f, mile_cents))
            blocks.append(
                f'<tr><td style="padding:14px 0;border-top:1px solid {LINE}">'
                f'<div style="font-family:{SERIF};font-size:18px;color:{INK}">{_e(head)}</div>'
                f'<div style="font-family:{SANS};font-size:12px;color:{MUTED};margin-top:2px">{_e(airline)}</div>'
                f'<div style="font-family:{SANS};font-size:16px;font-weight:700;color:{HOT if f.kind == "anomaly" else INK};'
                f'margin-top:8px">{_e(price)}</div>{rows}'
                f'<div style="margin-top:8px;font-family:{SANS};font-size:12px">'
                f'<a href="{html.escape(link)}" style="color:{ACCENT}">Voir sur seats.aero</a> · '
                f'<a href="https://wwws.airfrance.fr/" style="color:{ACCENT}">Réserver sur airfrance.fr</a></div>'
                f'</td></tr>')
            text += [head, airline, price, *facts(cfg, f, mile_cents), link, ""]
    if weekly:
        blocks.append(f'<tr><td style="padding:28px 0 8px;font-family:{SANS};font-size:11px;letter-spacing:.14em;'
                      f'text-transform:uppercase;color:{ACCENT};font-weight:700">Le meilleur de la semaine</td></tr>')
        text += ["LE MEILLEUR DE LA SEMAINE", ""]
        for w in weekly:
            line = f"{w['way']} · {w['cabin']} · {n(w['miles'])} miles + {n(w['taxes'])} € ({w['when']})"
            blocks.append(f'<tr><td style="padding:4px 0;font-family:{SANS};font-size:13px;color:{INK}">{_e(line)}</td></tr>')
            text.append(line)
    body = (f'<!doctype html><html><body style="margin:0;background:#f6f7f9">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f6f7f9">'
            f'<tr><td align="center" style="padding:24px 12px">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;'
            f'background:#ffffff;padding:24px 24px 28px">'
            f'<tr><td style="font-family:{SANS};font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:{MUTED}">'
            f'Radar premium Flying Blue · {_e(today)}</td></tr>'
            f'<tr><td style="font-family:{SERIF};font-size:24px;color:{INK};padding-top:6px">{_e(summary)}</td></tr>'
            f'<tr><td style="font-family:{SANS};font-size:12px;color:{MUTED};padding-top:6px">Air France · KLM, '
            f'{" et ".join(CABIN[c].lower() if c != "first" else "La Première" for c in cabins)}, toute l\'Europe ⇄ le monde, 12 mois. Ton mile te coûte '
            f'{str(mile_cents).replace(".", ",")} c€.</td></tr>'
            + "".join(blocks) +
            f'<tr><td style="padding-top:24px;font-family:{SANS};font-size:11px;color:{MUTED}">Données seats.aero Pro du '
            f'{now:%d/%m %H:%M} UTC. Prix à confirmer sur airfrance.fr au moment de réserver.'
            f'</td></tr></table></td></tr></table></body></html>')
    return body, "\n".join(text)


def send(subject: str, html_body: str, text_body: str) -> bool:
    host, user, pwd, to = (os.getenv(k) for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "ALERT_EMAIL_TO"))
    if not all((host, user, pwd, to)):
        log.info("E-mail not configured (SMTP_HOST / SMTP_USER / SMTP_PASSWORD / ALERT_EMAIL_TO)")
        return False
    recipients = [x.strip() for x in to.split(",") if x.strip()]
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, os.getenv("SMTP_FROM") or user, ", ".join(recipients)
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    try:
        with smtplib.SMTP_SSL(host, int(os.getenv("SMTP_PORT") or 465), timeout=30) as s:
            s.login(user, pwd)
            s.send_message(msg, to_addrs=recipients)
        log.info("E-mail sent to %d recipient(s)", len(recipients))
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("E-mail failed: %s", e)
        return False
