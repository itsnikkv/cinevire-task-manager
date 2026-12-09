"""Check-in handling with diagnostic outcomes and persistent deduplication."""
import re
from uuid import uuid4
from tracker import IST, now
from delivery import render


# Match check-in phrases, not arbitrary occurrences of "morning" in work chat.
# Preserve existing Good Morning / GM prefix behavior.
_GREETING = re.compile(
    r'^(?:good[\s\-]+morning|gm)\b', re.I
)
_SHORT_CHECKIN = re.compile(
    r'^(?:morning|(?:signing|singing|sign|signed|logging|log|logged)[\s\-]*in|'
    r'check(?:ing|ed)?[\s\-]*in|present|online)'
    r'(?:[\s,]+(?:team|everyone|all|guys|folks))?'
    r'(?:[\s]*[!.,:;\-–—]+.*|[\s]+(?:signing|singing|signed|logging|logged|checking)[\s\-]*in[!. ]*|[\s]*[☀🌞👋✅🙌👍\ufe0f]+[\s]*|[\s]*)$', re.I
)


def is_checkin(text):
    text = (text or '').strip()
    return bool(_GREETING.match(text) or _SHORT_CHECKIN.fullmatch(text))


def key_for(user, dt=None):
    return f'{(dt or now()).astimezone(IST).date()}:checkin:{user}'


def status(db, user, dt=None):
    with db.lock:
        row = db.db.execute('SELECT state,error FROM notices WHERE key=?', (key_for(user,dt),)).fetchone()
        return dict(row) if row else None


def reset(db, user, dt=None):
    """Archive today's existing check-in key, preserving the delivery history."""
    key = key_for(user, dt)
    with db.tx() as c:
        row = c.execute('SELECT state FROM notices WHERE key=?', (key,)).fetchone()
        if not row: return 'No check-in recorded today.'
        if row['state'] in ('pending','sending'):
            return 'Check-in is still queued or sending; wait for its outcome before resetting.'
        c.execute('UPDATE notices SET key=? WHERE key=?', (key+':archived:'+uuid4().hex, key))
        return 'Today’s check-in reset for your account only. Send a new Good morning message.'


def process(db, event, watch, dt=None):
    """Return an explicit outcome; never log message text or queue unlisted users."""
    if event.get('subtype') or event.get('bot_id') or not event.get('user'):
        return 'non-human or message subtype ignored'
    if event.get('channel') not in watch:
        return 'channel not in WATCH_CHANNEL_IDS'
    if not is_checkin(event.get('text')):
        return 'not a morning greeting'
    user = event['user']; dt = dt or now()
    if dt.astimezone(IST).weekday() == 6: return 'Sunday: check-ins disabled'
    key = key_for(user, dt)
    with db.lock:
        if user not in db.allowed(): return 'sender not on reminder allowlist'
        if not render(db, {'user_id':user,'kind':'checkin','task_id':None},dt):
            return 'no pending tasks or reviews; no check-in key consumed'
        previous = status(db,user,dt)
        if previous:
            state = previous['state']
            if state == 'skipped':
                # No message was sent. Preserve the old row and permit a new check-in.
                reset(db,user,dt)
            else:
                return f'check-in already recorded today: {state}' + (f" ({previous['error']})" if previous['error'] else '')
        db.enqueue(key,'checkin',user)
        return 'check-in queued'
