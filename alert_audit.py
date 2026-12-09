import sqlite3, json, sys, os
path = sys.argv[1] if len(sys.argv) > 1 else os.getenv("FOJ_DB_PATH", "data/foj_state.sqlite3")
if not os.path.exists(path):
    sys.exit(f"DB not found: {path} (run from the project root, or pass the path)")
db = sqlite3.connect(f"file:{path}?mode=ro", uri=True); db.row_factory = sqlite3.Row
q = lambda sql, *a: db.execute(sql, a).fetchall()

print("== OUTBOX BY STATUS")
for r in q("SELECT status, COUNT(*) n FROM outbox GROUP BY status"): print(f"  {r['status']}: {r['n']}")

print("\n== FAILED (dead-lettered, never retried again)")
rows = q("SELECT id, chat_id, event_type, setup_id, attempts, last_error, created_at FROM outbox WHERE status='failed' ORDER BY id DESC LIMIT 15")
for r in rows: print(f"  #{r['id']} chat={r['chat_id']} {r['event_type']} {r['setup_id'][:28]} created={r['created_at']} err={r['last_error']}")
if not rows: print("  none")

print("\n== SUBSCRIBERS")
m = q("SELECT value FROM meta WHERE key='alerts:chats'")
chats = json.loads(m[0]["value"]) if m else []
print(f"  /alerts chats: {chats}   (plus FOJ_ALERT_CHAT_ID from .env, if set)")
if len(chats) > 1: print("  !! more than one chat: extra chats bypass cold-start seeding (see notes)")

print("\n== SYMBOLS SEEDED (first scan done)")
seeded = [r["key"].split(":", 2)[2] for r in q("SELECT key FROM meta WHERE key LIKE 'alerts:seeded:%' ORDER BY key")]
print(f"  {len(seeded)}: {', '.join(seeded) or 'none'}")

print("\n== LAST 20 EVENTS  (alerted = outbox row exists for that event)")
rows = q("""SELECT e.created_at, s.symbol, e.event_type,
            (SELECT COUNT(*) FROM outbox o WHERE o.setup_id=e.setup_id AND o.event_type=e.event_type
             AND o.event_time=e.event_time) AS queued,
            (SELECT COUNT(*) FROM outbox o WHERE o.setup_id=e.setup_id AND o.event_type=e.event_type
             AND o.event_time=e.event_time AND o.status='sent') AS sent,
            (SELECT COUNT(*) FROM outbox o WHERE o.setup_id=e.setup_id AND o.event_type=e.event_type
             AND o.event_time=e.event_time AND o.status='failed') AS failed
            FROM events e JOIN setups s ON s.setup_id=e.setup_id ORDER BY e.id DESC LIMIT 20""")
for r in rows:
    if r["failed"]: flag = "FAILED (lost)"
    elif r["sent"]: flag = "sent"
    elif r["queued"]: flag = "pending"
    else: flag = "no-alert"
    print(f"  {r['created_at']}  {r['symbol']:8} {r['event_type']:18} {flag}")
print("\n  'no-alert' is EXPECTED for a symbol's first scan (silent seed) or while no chat is subscribed.")
print("  'no-alert' on a NEW event for an already-seeded symbol while subscribed = a missed alert.")

print("\n== LAST EVENT PER SYMBOL")
for r in q("SELECT s.symbol, MAX(e.created_at) t FROM events e JOIN setups s ON s.setup_id=e.setup_id GROUP BY s.symbol ORDER BY t DESC"):
    print(f"  {r['symbol']:8} {r['t']}")
