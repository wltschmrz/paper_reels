"""Digest notification e-mails.

If SR_SMTP_HOST is configured the message is sent over SMTP (STARTTLS by default); otherwise it is
written to the local outbox (data/outbox/*.eml + `emails` table) and can be viewed on the site's
dev mailbox page.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import logging
import os
import secrets
import smtplib
from datetime import date, timedelta
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from . import config, db

log = logging.getLogger(__name__)


FROM_NAME = os.environ.get("SR_SMTP_FROM_NAME", "ScholarShorts Digest")
# "light" (default): a short, personal-looking HTML mail without banner, button, images or bulk-mail headers,
# which Gmail files under Primary (phone notifications) instead of Promotions. "rich": the designed
# ScholarShorts newsletter with logo, hero and button, plus List-Unsubscribe headers.
MAIL_STYLE = os.environ.get("SR_MAIL_STYLE", "light")
LIST_HEADERS = os.environ.get("SR_MAIL_LIST_HEADERS", "1" if MAIL_STYLE == "rich" else "0") == "1"
LOGO_CID = "scholarshorts-logo"


def _secret() -> bytes:
    s = db.kv_get("mail_secret")
    if not s:
        s = secrets.token_hex(32)
        db.kv_set("mail_secret", s)
    return s.encode()


def unsubscribe_token(user_id: int) -> str:
    return hmac.new(_secret(), f"unsub:{user_id}".encode(), hashlib.sha256).hexdigest()[:32]


def unsubscribe_url(user_id: int) -> str:
    return f"{config.base_url()}/api/unsubscribe?u={user_id}&t={unsubscribe_token(user_id)}"


def _fmt_day(d: str) -> str:
    return date.fromisoformat(d).strftime("%a, %d %b %Y")


def compose_digest(user: dict, digest_date: str, items: list[dict], n_total: int, n_shown: int) -> tuple[str, str, str]:
    url = f"{config.base_url()}/#/digest/{digest_date}?src=email"
    # e.g. "📗 Paper Digest (10 Dec 2026)" — the green book stands out in the inbox and matches the teal brand
    subject = f"\U0001F4D7 Paper Digest ({date.fromisoformat(digest_date).strftime('%d %b %Y')})"
    lines = [f"Hi {user['name']},", "",
             f"{n_shown} of {n_total} new papers in today's digest match your research interests.",
             f"Open your digest: {url}", "", "Top papers:"]
    for it in items:
        lines.append(f"  [{it['score']:>3}] {it['title']} — {', '.join(it['authors'][:3])}{' et al.' if len(it['authors']) > 3 else ''}")
    lines += ["", "Rate papers with like/dislike on the site to improve tomorrow's recommendations.",
              f"Change e-mail days: {config.base_url()}/#/settings",
              f"Unsubscribe: {unsubscribe_url(user['id'])}"]
    text = "\n".join(lines)

    def row(it):
        sc = it["score"]
        bg, fg = ("#147d73", "#ffffff") if sc >= 50 else (("#cfe8de", "#0f5c54") if sc >= 0 else ("#eef1f2", "#6f7a80"))
        nb = it.get("notable") or {}  # highly cited authors (>= 10k citations) in green, kept even if truncated
        names = it["authors"][:4] + [a for a in it["authors"][4:] if a in nb]
        au = ", ".join(f'<span style="color:#1f8f5f;font-weight:700">{html.escape(a)}&#9733;</span>' if a in nb
                       else html.escape(a) for a in names) + (" et al." if len(it["authors"]) > len(names) else "")
        return (f'<tr><td style="padding:14px 0;border-top:1px solid #e8ebed;vertical-align:top;width:58px">'
                f'<div style="background:{bg};color:{fg};font-weight:800;border-radius:6px;text-align:center;'
                f'padding:5px 0;font-family:Arial,sans-serif;font-size:14px;width:46px">{sc}</div></td>'
                f'<td style="padding:14px 0;border-top:1px solid #e8ebed;font-family:Arial,sans-serif">'
                f'<a href="{config.base_url()}/#/paper/{html.escape(it["id"])}" style="color:#133e3b;font-weight:700;'
                f'text-decoration:none;font-size:15px;line-height:1.35">{html.escape(it["title"])}</a>'
                f'<div style="color:#7b858b;font-size:12px;margin-top:4px">{au}</div>'
                f'<div style="color:#147d73;font-size:11px;margin-top:4px">{html.escape(it.get("category_path") or "")}</div></td></tr>')

    font = "font-family:Arial,Helvetica,sans-serif"
    body = f"""<!doctype html><html><body style="margin:0;background:#f7f8fa">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#f7f8fa;padding:28px 0"><tr><td align="center">
<table width="640" cellpadding="0" cellspacing="0" style="background:#ffffff;border:1px solid #e3e8e9;border-radius:10px;overflow:hidden">
<tr><td align="center" style="padding:26px 24px;{font};font-size:22px;font-weight:800;color:#133e3b;letter-spacing:-0.5px">
<img src="cid:{LOGO_CID}" width="34" height="34" alt="" style="vertical-align:middle;border-radius:8px;margin-right:8px"/>Scholar<span style="color:#147d73">Shorts</span></td></tr>
<tr><td align="center" style="background:#eaf4f1;padding:30px 24px;{font};color:#28343a">
<div style="font-size:24px;font-weight:800;color:#133e3b">ScholarShorts Digest</div>
<div style="font-size:14px;color:#7b858b;margin-top:6px">{_fmt_day(digest_date)}</div>
<div style="font-size:15px;margin-top:18px">We found <b>{n_shown} papers</b> relevant to your interests<br/>(of {n_total:,} new papers).</div>
<div style="margin-top:22px"><a href="{url}" style="background:#147d73;color:#ffffff;padding:13px 28px;border-radius:7px;
text-decoration:none;font-weight:700;font-size:15px">View Full Digest &rarr;</a></div></td></tr>
<tr><td style="padding:26px 36px 10px;{font};color:#28343a;font-size:14px">
<p style="margin:0 0 6px"><b>Dear {html.escape(user['name'])},</b></p>
<p style="margin:0 0 14px;color:#5f6b70">Here are today's most relevant papers, ranked by your personal model.</p>
<table width="100%" cellpadding="0" cellspacing="0">{''.join(row(i) for i in items)}</table></td></tr>
<tr><td style="padding:10px 36px 28px;{font};color:#9ca5aa;font-size:11px;line-height:1.6">
Relevance ranges from -100 to 100. Like or dislike papers on the site to refine tomorrow's ranking.<br/>
You receive this because you signed up for ScholarShorts digests.
<a href="{config.base_url()}/#/settings" style="color:#147d73">Manage e-mail days</a> ·
<a href="{unsubscribe_url(user['id'])}" style="color:#147d73">Unsubscribe</a> · ScholarShorts research prototype</td></tr>
</table></td></tr></table></body></html>"""
    if MAIL_STYLE != "rich":
        body = _light_html(user, f"Paper Digest &middot; {_fmt_day(digest_date)}",
                           f"<b>{n_shown}</b> of {n_total:,} new papers match your interests today.", items, url)
    return subject, text, body


def week_label(monday: str) -> str:
    a = date.fromisoformat(monday)
    b = a + timedelta(days=6)
    return f"{a:%d %b} – {b:%d %b %Y}" if a.year == b.year else f"{a:%d %b %Y} – {b:%d %b %Y}"


def compose_weekly(user: dict, monday: str, items: list[dict], n_total: int, n_shown: int) -> tuple[str, str, str]:
    """Monday e-mail for readers who catch up weekly: the best papers posted Mon–Sun of the given week."""
    url = f"{config.base_url()}/#/weekly/{monday}?src=email"
    subject = f"\U0001F4D7 Weekly Paper Digest ({week_label(monday)})"
    lines = [f"Hi {user['name']},", "",
             f"{n_shown} of {n_total:,} papers posted in the week of {week_label(monday)} match your interests.",
             f"Open your weekly digest: {url}", "", "Top papers of the week:"]
    for it in items:
        lines.append(f"  [{it['score']:>3}] {it['title']} — {', '.join(it['authors'][:3])}{' et al.' if len(it['authors']) > 3 else ''}")
    lines += ["", f"E-mail settings: {config.base_url()}/#/settings", f"Unsubscribe: {unsubscribe_url(user['id'])}"]
    html_ = _light_html(user, f"Weekly Paper Digest &middot; {week_label(monday)}",
                        f"<b>{n_shown}</b> of {n_total:,} papers posted last week match your interests. "
                        f"Here are the best ones in case you missed them.", items, url, button="Open your weekly digest")
    return subject, "\n".join(lines), html_


def _light_html(user: dict, heading: str, lead: str, items: list[dict], url: str, button: str = "Open your digest") -> str:
    """Clean card layout with inline styles only — no images, banner or big button (those, plus bulk-mail
    headers, are what move a mail to Gmail's Promotions tab)."""
    F = "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"

    def pill(sc):
        bg, fg = ("#147d73", "#ffffff") if sc >= 50 else (("#d9efe8", "#0f5c54") if sc >= 0 else ("#eef1f2", "#6f7a80"))
        return (f'<span style="display:inline-block;min-width:30px;text-align:center;background:{bg};color:{fg};'
                f'font-weight:800;font-size:13px;border-radius:999px;padding:3px 9px">{sc}</span>')

    def authors(it):
        nb = it.get("notable") or {}
        names = it["authors"][:4] + [a for a in it["authors"][4:] if a in nb]
        return ", ".join(f'<span style="color:#1f8f5f;font-weight:700">{html.escape(a)}&#9733;</span>' if a in nb
                         else html.escape(a) for a in names) + (" et al." if len(it["authors"]) > len(names) else "")

    def card(it):
        ks = (it.get("key_sentence") or "").strip()
        ks = ks if len(ks) <= 220 else ks[:217].rsplit(" ", 1)[0] + "…"
        return (f'<div style="border:1px solid #e3e8e9;border-radius:12px;padding:14px 16px;margin:0 0 12px;background:#ffffff">'
                f'<div style="margin:0 0 8px">{pill(it["score"])}'
                f'<span style="color:#147d73;font-size:11px;font-weight:700;letter-spacing:.3px;margin-left:8px">'
                f'{html.escape((it.get("category_path") or "").replace(" > ", " › "))}</span></div>'
                f'<a href="{config.base_url()}/#/paper/{html.escape(it["id"])}" style="color:#133e3b;font-size:16px;font-weight:700;'
                f'line-height:1.35;text-decoration:none">{html.escape(it["title"])}</a>'
                f'<div style="color:#6b767b;font-size:12.5px;margin-top:5px">{authors(it)}</div>'
                + (f'<div style="color:#3c4a50;font-size:13px;line-height:1.5;margin-top:8px;padding-left:10px;'
                   f'border-left:3px solid #9fd6c9">{html.escape(ks)}</div>' if ks else "")
                + '</div>')

    cards = "".join(card(it) for it in items) or \
        '<p style="color:#6b767b">No paper passed your relevance threshold today.</p>'
    return (f'<div style="background:#f4f7f6;padding:24px 12px">'
            f'<div style="{F};max-width:600px;margin:0 auto;color:#28343a;font-size:14px;line-height:1.5">'
            f'<div style="font-size:20px;font-weight:800;letter-spacing:-.3px;color:#133e3b">Scholar<span style="color:#147d73">Shorts</span></div>'
            f'<div style="color:#6b767b;font-size:13px;margin:2px 0 18px">{heading}</div>'
            f'<p style="margin:0 0 6px">Hi {html.escape(user["name"])},</p>'
            f'<p style="margin:0 0 16px">{lead} '
            f'<a href="{url}" style="color:#147d73;font-weight:700;text-decoration:none">{button} &rarr;</a></p>'
            f'{cards}'
            f'<p style="color:#6b767b;font-size:12px;margin:16px 0 0">Scores are your personal relevance (-100 to 100); '
            f'<span style="color:#1f8f5f;font-weight:700">green&#9733;</span> marks authors with 10k+ citations. '
            f'Like or dislike papers on the site to tune tomorrow\'s list.</p>'
            f'<p style="color:#9ca5aa;font-size:11px;margin:10px 0 0">ScholarShorts research prototype &middot; '
            f'<a href="{config.base_url()}/#/settings" style="color:#9ca5aa">e-mail settings</a> &middot; '
            f'<a href="{unsubscribe_url(user["id"])}" style="color:#9ca5aa">unsubscribe</a></p>'
            f'</div></div>')

def send(user: dict, subject: str, text: str, body: str, digest_date: str | None = None) -> str:
    # no header folding: long ASCII headers (List-Unsubscribe URL) must not become RFC 2047 encoded words
    msg = EmailMessage(policy=policy.SMTP.clone(max_line_length=998))
    msg["Subject"] = subject
    msg["From"] = formataddr((FROM_NAME, config.SMTP_FROM))
    msg["To"] = user["email"]
    msg["Reply-To"] = config.SMTP_FROM
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=config.SMTP_FROM.split("@")[-1] if "@" in config.SMTP_FROM else None)
    # one-click unsubscribe (RFC 8058) — required by Gmail/Yahoo for bulk senders, lowers the spam score
    if LIST_HEADERS:  # bulk-sender headers; they also make Gmail file the mail under Promotions
        unsub = unsubscribe_url(user["id"])
        msg["List-Unsubscribe"] = f"<{unsub}>, <mailto:{config.SMTP_FROM}?subject=unsubscribe>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text)
    msg.add_alternative(body, subtype="html")
    logo = config.WEB_DIR / "img" / "icon-64.png"  # embedded, not fetched from the server (raw IPs look phishy)
    if logo.exists() and f"cid:{LOGO_CID}" in body:
        msg.get_payload()[1].add_related(logo.read_bytes(), "image", "png", cid=f"<{LOGO_CID}>")
    status, err = "outbox", None
    if config.SMTP_HOST:
        try:
            with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as s:
                if config.SMTP_STARTTLS:
                    s.starttls()
                if config.SMTP_USER:
                    s.login(config.SMTP_USER, config.SMTP_PASSWORD)
                s.send_message(msg)
            status = "sent"
        except Exception as e:  # keep a copy in the outbox when delivery fails
            status, err = "failed", str(e)[:500]
            log.warning("SMTP delivery to user %s failed: %s", user["id"], e)
    with db.tx() as c:
        cur = c.execute("INSERT INTO emails (user_id, to_addr, subject, html, text, digest_date, status, error) "
                        "VALUES (?,?,?,?,?,?,?,?)", (user["id"], user["email"], subject, body, text, digest_date, status, err))
        eid = cur.lastrowid
    config.ensure_dirs()
    (config.OUTBOX_DIR / f"{eid:06d}_{digest_date or 'mail'}_{user['id']}.eml").write_bytes(bytes(msg))
    return status
