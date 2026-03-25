import sys
import os
import datetime
import json

# Add project root to path
sys.path.append(r'd:\2\Smart-Attendance-Final')

try:
    from app import app, get_db, init_db, today_range
    import sqlite3
except ImportError as e:
    print(f"Import error: {e}")
    sys.exit(1)

with app.app_context():
    init_db()
    db = get_db()
    
    # Range check
    s, e = today_range()
    print(f"Today range: {s} to {e}")
    
    # Mock a mark-attendance call
    # We need a student ID. Let's find one.
    student = db.execute("SELECT id, username FROM user WHERE role='student' LIMIT 1").fetchone()
    if not student:
        print("No student found. Seeding...")
        from app import seed_data
        seed_data()
        student = db.execute("SELECT id, username FROM user WHERE role='student' LIMIT 1").fetchone()

    print(f"Testing with student: {student['username']} (ID: {student['id']})")
    
    # Delete any existing attendance for today to start fresh
    db.execute("DELETE FROM attendance WHERE user_id=? AND timestamp BETWEEN ? AND ?", (student['id'], s, e))
    db.commit()
    
    # Verify mark_attendance logic
    # We'll simulate the body data
    data = {
        'student_id': student['id'],
        'qr_data': json.dumps({'session_id': 'test-session', 'issued_at': datetime.datetime.utcnow().timestamp()}),
        'status': 'present'
    }
    
    # Manual insertion to test if query finds it
    now_str = datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
    db.execute("INSERT INTO attendance (user_id, status, trust_score, method, timestamp) VALUES (?,?,?,?,?)",
               (student['id'], 'present', 95.0, 'test', now_str))
    db.commit()
    print(f"Inserted attendance at {now_str}")
    
    # Check if live-feed query finds it
    rows = db.execute("""
        SELECT a.id, u.username
        FROM attendance a JOIN user u ON a.user_id=u.id
        WHERE a.timestamp BETWEEN ? AND ?
        ORDER BY a.timestamp DESC""", (s, e)).fetchall()
    
    found = any(r['username'] == student['username'] for r in rows)
    if found:
        print("SUCCESS: Record found in Today's range!")
    else:
        print("FAILURE: Record NOT found in Today's range.")
        print(f"Records found: {[dict(r) for r in rows]}")
