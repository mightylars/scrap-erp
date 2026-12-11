import os, shutil, socket, secrets, functools, time
import libsql_experimental as libsql
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify, make_response
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'misri-shah-scrap-erp-secret-key-2026')
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax')
DB = 'scrap_tycoon.db'
TURSO_URL = os.environ.get('TURSO_DATABASE_URL', '')
TURSO_TOKEN = os.environ.get('TURSO_AUTH_TOKEN', '')
os.makedirs('Backups', exist_ok=True)
os.makedirs('static', exist_ok=True)

class DictRow(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)

class SyncDB:
    def __init__(self, conn):
        self.conn = conn
    def _wrap(self, cur):
        if cur.description:
            cols = [d[0] for d in cur.description]
            rows = [DictRow(zip(cols, r)) for r in cur.fetchall()]
        else:
            rows = []
        class Res:
            def __init__(self, r, lid): self._r, self.lastrowid = r, lid
            def fetchone(self): return self._r[0] if self._r else None
            def fetchall(self): return self._r
        return Res(rows, getattr(cur, 'lastrowid', None))
    def execute(self, sql, params=()):
        cur = self.conn.execute(sql, tuple(params))
        return self._wrap(cur)
    def cursor(self): return self
    def commit(self):
        self.conn.commit()
        if TURSO_URL and TURSO_TOKEN:
            try: self.conn.sync()
            except Exception: pass
    def close(self):
        try: self.conn.close()
        except Exception: pass

def get_db():
    if TURSO_URL and TURSO_TOKEN:
        c = libsql.connect(DB, sync_url=TURSO_URL, auth_token=TURSO_TOKEN)
        try: c.sync()
        except Exception: pass
    else:
        c = libsql.connect(DB)
    return SyncDB(c)


def num_to_words(n):
    n = int(round(abs(n)))
    if n == 0: return "Zero Rupees Only"
    ones = ["","One","Two","Three","Four","Five","Six","Seven","Eight","Nine","Ten","Eleven","Twelve","Thirteen","Fourteen","Fifteen","Sixteen","Seventeen","Eighteen","Nineteen"]
    tens = ["","","Twenty","Thirty","Forty","Fifty","Sixty","Seventy","Eighty","Ninety"]
    def two(x): return ones[x] if x < 20 else tens[x//10] + (" " + ones[x%10] if x%10 else "")
    def three(x): return (ones[x//100] + " Hundred " if x>=100 else "") + two(x%100)
    res = ""
    if n >= 10000000: res += three(n//10000000) + " Crore "; n %= 10000000
    if n >= 100000: res += two(n//100000) + " Lakh "; n %= 100000
    if n >= 1000: res += two(n//1000) + " Thousand "; n %= 1000
    if n > 0: res += three(n)
    return "Rupees " + res.strip() + " Only"

app.jinja_env.globals.update(num_to_words=num_to_words)

def login_required(f):
    @functools.wraps(f)
    def w(*a, **k):
        if not session.get('role'): return redirect(url_for('login'))
        return f(*a, **k)
    return w

def admin_required(f):
    @functools.wraps(f)
    def w(*a, **k):
        if not session.get('role'): return redirect(url_for('login'))
        if session.get('role') != 'ADMIN': return redirect(url_for('gatepass'))
        return f(*a, **k)
    return w

def pw_ok(stored, given):
    stored = stored or ''
    if stored.startswith(('pbkdf2:', 'scrypt:')): return check_password_hash(stored, given)
    return stored == given

def now_parts(date_str=None):
    """Returns (display_dt, iso_date). Supports back-dated entries (YYYY-MM-DD)."""
    n = datetime.now()
    try: d = datetime.strptime(date_str, "%Y-%m-%d") if date_str else n
    except ValueError: d = n
    d = d.replace(hour=n.hour, minute=n.minute, second=n.second)
    return d.strftime("%d-%m-%Y %I:%M %p"), d.strftime("%Y-%m-%d")

def post(cur, dt, iso, ref, vtype, mode, acc, party, desc, dr=0, cr=0):
    cur.execute("INSERT INTO ledger_entries (date,iso_date,ref_no,voucher_type,pay_method,account_name,party_name,description,debit,credit) VALUES (?,?,?,?,?,?,?,?,?,?)", (dt, iso, ref, vtype, mode, acc, party, desc, dr, cr))

_fails = {}

def init_db():
    c = get_db()
    c.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, shop_name TEXT, address TEXT, phone TEXT, gmail TEXT, print_header INTEGER, admin_user TEXT, admin_pass TEXT, op_user TEXT, op_pass TEXT)")
    if c.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0:
        c.execute("INSERT INTO settings VALUES (1, 'AL-MADINA SCRAP & METAL GROUP', 'Main Iron Market, Misri Shah, Lahore', '0300-0000000', 'info@almadinascrap.com', 1, 'admin', '1234', 'operator', '1234')")
    c.execute("CREATE TABLE IF NOT EXISTS accounts (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, category TEXT, sub_type TEXT, opening_bal REAL DEFAULT 0)")
    for name, cat, sub, ob in [('Cash in Hand','ASSET','CASH',0),('Meezan Bank','ASSET','BANK',0),('Scrap Purchases','EXPENSE','DIRECT',0),('Scrap Sales','INCOME','DIRECT',0),('Mazdoori & Loading','EXPENSE','INDIRECT',0),('Kanta & Kiraya','EXPENSE','INDIRECT',0),('Owner Capital','EQUITY','CAPITAL',0)]:
        c.execute("INSERT OR IGNORE INTO accounts (name, category, sub_type, opening_bal) VALUES (?,?,?,?)", (name, cat, sub, ob))
    c.execute("CREATE TABLE IF NOT EXISTS inventory_items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, godam TEXT, buy_rate REAL DEFAULT 0, sell_rate REAL DEFAULT 0, unit TEXT DEFAULT 'MANN_37')")
    for it, gd, br, sr, un in [('Loha (Iron Scrap)','Iron Yard (Godam 1)',8500,8800,'MANN_37'),('Copper (Tamba)','Non-Ferrous Store',2650,2750,'KG'),('Aluminum (Silver)','Non-Ferrous Store',720,760,'KG'),('Brass (Pital)','Non-Ferrous Store',1650,1720,'KG')]:
        c.execute("INSERT OR IGNORE INTO inventory_items (name, godam, buy_rate, sell_rate, unit) VALUES (?,?,?,?,?)", (it, gd, br, sr, un))
    c.execute("CREATE TABLE IF NOT EXISTS parties (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, phone TEXT, address TEXT, opening_bal REAL DEFAULT 0)")
    c.execute("CREATE TABLE IF NOT EXISTS ledger_entries (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, iso_date TEXT, ref_no TEXT, voucher_type TEXT, pay_method TEXT, account_name TEXT, party_name TEXT, description TEXT, debit REAL DEFAULT 0, credit REAL DEFAULT 0)")
    c.execute("CREATE TABLE IF NOT EXISTS bills (id INTEGER PRIMARY KEY AUTOINCREMENT, bill_no TEXT, date TEXT, iso_date TEXT, type TEXT, party_name TEXT, vehicle_no TEXT, extra_charges REAL, total_amount REAL, paid_amount REAL, pay_mode TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS bill_items (id INTEGER PRIMARY KEY AUTOINCREMENT, bill_id INTEGER, item_name TEXT, godam TEXT, gross_wt REAL, tare_wt REAL, ded_val REAL, ded_type TEXT, net_wt_kg REAL, rate REAL, rate_unit TEXT, amount REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS gate_passes (id INTEGER PRIMARY KEY AUTOINCREMENT, slip_no TEXT, date TEXT, type TEXT, party_name TEXT, vehicle_no TEXT, item_name TEXT, gross_wt REAL, status TEXT DEFAULT 'PENDING')")
    c.execute("CREATE TABLE IF NOT EXISTS saudas (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, type TEXT, party_name TEXT, item_name TEXT, total_mann REAL, delivered_mann REAL DEFAULT 0, rate REAL)")
    c.execute("CREATE TABLE IF NOT EXISTS cheques (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, due_date TEXT, type TEXT, party_name TEXT, bank_name TEXT, cheque_no TEXT, amount REAL, status TEXT DEFAULT 'PENDING')")
    try: c.execute("ALTER TABLE bills ADD COLUMN status TEXT DEFAULT 'ACTIVE'")
    except Exception: pass
    c.commit()
    c.close()

init_db()

def get_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except: return "127.0.0.1"

def get_acc_balance(c, acc_name):
    acc = c.execute("SELECT * FROM accounts WHERE name=?", (acc_name,)).fetchone()
    if not acc: return 0
    res = c.execute("SELECT SUM(debit) as d, SUM(credit) as cr FROM ledger_entries WHERE account_name=?", (acc_name,)).fetchone()
    d, cr = (res['d'] or 0), (res['cr'] or 0)
    return (acc['opening_bal'] + d - cr) if acc['category'] in ['ASSET', 'EXPENSE'] else (acc['opening_bal'] + cr - d)

def get_party_balance(c, party_name):
    p = c.execute("SELECT * FROM parties WHERE name=?", (party_name,)).fetchone()
    if not p: return 0
    res = c.execute("SELECT SUM(debit) as d, SUM(credit) as cr FROM ledger_entries WHERE party_name=?", (party_name,)).fetchone()
    return p['opening_bal'] + (res['d'] or 0) - (res['cr'] or 0)

def get_stock_valuation(c):
    items = c.execute("SELECT * FROM inventory_items ORDER BY godam, name").fetchall()
    stock_list, total_val = [], 0
    for i in items:
        name = i['name']
        p_res = c.execute("SELECT SUM(bi.net_wt_kg) as w, SUM(bi.amount) as a FROM bill_items bi JOIN bills b ON bi.bill_id=b.id WHERE bi.item_name=? AND b.type='PURCHASE' AND COALESCE(b.status,'ACTIVE')!='CANCELLED'", (name,)).fetchone()
        s_res = c.execute("SELECT SUM(bi.net_wt_kg) as w FROM bill_items bi JOIN bills b ON bi.bill_id=b.id WHERE bi.item_name=? AND b.type='SALE' AND COALESCE(b.status,'ACTIVE')!='CANCELLED'", (name,)).fetchone()
        bw, ba, sw = (p_res['w'] or 0), (p_res['a'] or 0), (s_res['w'] or 0)
        net_kg = max(0, bw - sw)
        avg_rate = (ba / bw) if bw > 0 else i['buy_rate']
        val = round(net_kg * avg_rate)
        total_val += val
        stock_list.append({'id': i['id'], 'item': name, 'godam': i['godam'], 'buy_rate': i['buy_rate'], 'sell_rate': i['sell_rate'], 'unit': i['unit'], 'net_kg': net_kg, 'avg_rate': avg_rate, 'value': val})
    return stock_list, total_val

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        ip = request.remote_addr
        cnt, until = _fails.get(ip, (0, 0))
        if until > time.time():
            flash("Bohat zyada galat koshishein. 1 minute baad dobara try karein.")
            return render_template('index.html', page='login')
        c = get_db()
        s = c.execute("SELECT * FROM settings WHERE id=1").fetchone()
        u, p = request.form['username'], request.form['password']
        role = None
        if u == s['admin_user'] and pw_ok(s['admin_pass'], p):
            role = 'ADMIN'
            if not s['admin_pass'].startswith(('pbkdf2:', 'scrypt:')):
                c.execute("UPDATE settings SET admin_pass=? WHERE id=1", (generate_password_hash(p),)); c.commit()
        elif u == s['op_user'] and pw_ok(s['op_pass'], p):
            role = 'OPERATOR'
            if not s['op_pass'].startswith(('pbkdf2:', 'scrypt:')):
                c.execute("UPDATE settings SET op_pass=? WHERE id=1", (generate_password_hash(p),)); c.commit()
        c.close()
        if role:
            _fails.pop(ip, None)
            session['role'] = role
            return redirect(url_for('dashboard') if role == 'ADMIN' else url_for('gatepass'))
        cnt += 1
        _fails[ip] = (cnt, time.time() + 60 if cnt >= 5 else 0)
        flash("Galat Username ya Password!")
    return render_template('index.html', page='login')

@app.route('/logout')
def logout():
    if os.path.exists(DB): shutil.copy2(DB, f"Backups/auto_exit_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db")
    session.clear()
    return redirect(url_for('login'))

@app.route('/')
def dashboard():
    if not session.get('role'): return redirect(url_for('login'))
    if session.get('role') != 'ADMIN': return redirect(url_for('gatepass'))
    c = get_db()
    cash_bal = get_acc_balance(c, 'Cash in Hand')
    bank_bal = sum(get_acc_balance(c, b['name']) for b in c.execute("SELECT name FROM accounts WHERE sub_type='BANK'").fetchall())
    parties = c.execute("SELECT * FROM parties").fetchall()
    rec = sum(get_party_balance(c, p['name']) for p in parties if get_party_balance(c, p['name']) > 0)
    pay = sum(abs(get_party_balance(c, p['name'])) for p in parties if get_party_balance(c, p['name']) < 0)
    stock_list, stock_val = get_stock_valuation(c)
    tot_pur, tot_sal = get_acc_balance(c, 'Scrap Purchases'), get_acc_balance(c, 'Scrap Sales')
    pending_gp = c.execute("SELECT COUNT(*) FROM gate_passes WHERE status='PENDING'").fetchone()[0]
    pending_chq = c.execute("SELECT COUNT(*) FROM cheques WHERE status='PENDING'").fetchone()[0]
    s_ = c.execute("SELECT admin_pass, op_pass FROM settings WHERE id=1").fetchone()
    if not session.get('pw_warned') and (pw_ok(s_['admin_pass'], '1234') or pw_ok(s_['op_pass'], '1234')):
        flash("⚠️ Security: Default password '1234' abhi chal raha hai. Settings mein foran badal dein!"); session['pw_warned'] = 1
    c.close()
    return render_template('index.html', page='dashboard', cash_bal=cash_bal, bank_bal=bank_bal, receivable=rec, payable=pay, stock_val=stock_val, stock_list=stock_list, tot_pur=tot_pur, tot_sal=tot_sal, pending_gp=pending_gp, pending_chq=pending_chq, lan_ip=get_ip())

@app.route('/inventory', methods=['GET', 'POST'])
@admin_required
def inventory():
    if not session.get('role'): return redirect(url_for('login'))
    c = get_db()
    if request.method == 'POST':
        f = request.form
        if f['action'] == 'add':
            c.execute("INSERT OR IGNORE INTO inventory_items (name, godam, buy_rate, sell_rate, unit) VALUES (?,?,?,?,?)", (f['name'].strip(), f['godam'].strip(), float(f['buy_rate'] or 0), float(f['sell_rate'] or 0), f['unit']))
            flash("Naya Item Inventory mein Add Ho Gaya!")
        elif f['action'] == 'edit':
            old_name, new_name = f['old_name'], f['name'].strip()
            c.execute("UPDATE inventory_items SET name=?, godam=?, buy_rate=?, sell_rate=?, unit=? WHERE id=?", (new_name, f['godam'].strip(), float(f['buy_rate'] or 0), float(f['sell_rate'] or 0), f['unit'], int(f['id'])))
            c.execute("UPDATE bill_items SET item_name=?, godam=? WHERE item_name=?", (new_name, f['godam'].strip(), old_name))
            c.execute("UPDATE gate_passes SET item_name=? WHERE item_name=?", (new_name, old_name))
            c.execute("UPDATE saudas SET item_name=? WHERE item_name=?", (new_name, old_name))
            flash("Item Name, Godam aur Rate Update Ho Gaya!")
        c.commit()
    stock_list, total_val = get_stock_valuation(c)
    c.close()
    return render_template('index.html', page='inventory', stock_list=stock_list, total_val=total_val)

@app.route('/gatepass', methods=['GET', 'POST'])
def gatepass():
    if not session.get('role'): return redirect(url_for('login'))
    c = get_db()
    if request.method == 'POST':
        f = request.form
        sno, dt = "GP-" + datetime.now().strftime("%H%M%S"), datetime.now().strftime("%d-%m-%Y %I:%M %p")
        c.execute("INSERT INTO gate_passes (slip_no,date,type,party_name,vehicle_no,item_name,gross_wt) VALUES (?,?,?,?,?,?,?)", (sno, dt, f['type'], f['party_name'].strip(), f['vehicle_no'].upper(), f['item_name'], float(f['gross_wt'])))
        c.commit()
        flash(f"Gate Pass #{sno} Save Ho Gaya!")
    pending = c.execute("SELECT * FROM gate_passes WHERE status='PENDING' ORDER BY id DESC").fetchall()
    parties = c.execute("SELECT name FROM parties ORDER BY name").fetchall()
    items = c.execute("SELECT * FROM inventory_items ORDER BY name").fetchall()
    c.close()
    return render_template('index.html', page='gatepass', pending=pending, parties=parties, items=items)


@app.route('/billing', methods=['GET', 'POST'])
@login_required
def billing():
    c = get_db()
    if request.method == 'POST':
        f = request.form
        if f.get('quick_item'):
            c.execute("INSERT OR IGNORE INTO inventory_items (name, godam, buy_rate, sell_rate, unit) VALUES (?,?,?,?,?)", (f['q_name'].strip(), f['q_godam'].strip(), float(f['q_rate'] or 0), float(f['q_rate'] or 0), f['q_unit']))
            c.commit()
            flash(f"Naya Item '{f['q_name']}' Godam '{f['q_godam']}' mein add ho gaya!")
            return redirect(url_for('billing'))
        try:
            b_type, party, veh = f['type'], f['party_name'].strip(), f['vehicle_no'].upper()
            extra, paid, pay_mode = float(f['extra_charges'] or 0), max(0.0, float(f['paid_amount'] or 0)), f['pay_mode']
            items, godams, grosses, tares = request.form.getlist('item_name[]'), request.form.getlist('godam[]'), request.form.getlist('gross_wt[]'), request.form.getlist('tare_wt[]')
            deds, ded_types, rates, units = request.form.getlist('ded_val[]'), request.form.getlist('ded_type[]'), request.form.getlist('rate[]'), request.form.getlist('rate_unit[]')
            lines, mat_total, total_net_kg = [], 0, 0
            for i in range(len(items)):
                if not items[i].strip(): continue
                g, t, dv, dt_u = float(grosses[i] or 0), float(tares[i] or 0), float(deds[i] or 0), ded_types[i]
                r, u, gd = float(rates[i] or 0), units[i], godams[i]
                act = max(0, g - t)
                net = max(0, act - ((act * dv / 100) if dt_u == 'PERCENT' else dv))
                amt = round(net * r if u == 'KG' else ((net / 37.324) * r if u == 'MANN_37' else (net / 40.0) * r))
                mat_total += amt; total_net_kg += net
                lines.append((items[i].strip(), gd, g, t, dv, dt_u, net, r, u, amt))
        except (ValueError, IndexError):
            flash("❌ Weight / Rate mein galat number hai. Dobara check karein."); c.close(); return redirect(url_for('billing'))
        tot = round(mat_total + extra)
        if not party or not lines or mat_total <= 0:
            flash("❌ Party aur kam az kam ek item (net weight > 0) zaroori hai."); c.close(); return redirect(url_for('billing'))
        if paid > tot:
            flash(f"❌ Paid amount (Rs. {paid:,.0f}) bill total (Rs. {tot:,.0f}) se zyada nahi ho sakta."); c.close(); return redirect(url_for('billing'))
        dt, iso_dt = now_parts(f.get('bill_date'))
        gp_id = f.get('gp_id')
        cur = c.cursor()
        cur.execute("INSERT INTO bills (bill_no,date,iso_date,type,party_name,vehicle_no,extra_charges,total_amount,paid_amount,pay_mode,status) VALUES (?,?,?,?,?,?,?,?,?,?,'ACTIVE')", ('TMP', dt, iso_dt, b_type, party, veh, extra, tot, paid, pay_mode))
        bid = cur.lastrowid
        bno = f"MS-{datetime.now().strftime('%y%m%d')}-{bid:05d}"
        cur.execute("UPDATE bills SET bill_no=? WHERE id=?", (bno, bid))
        for (nm, gd, g, t, dv, dtu, net, r, u, amt) in lines:
            cur.execute("INSERT INTO bill_items (bill_id,item_name,godam,gross_wt,tare_wt,ded_val,ded_type,net_wt_kg,rate,rate_unit,amount) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (bid, nm, gd, g, t, dv, dtu, net, r, u, amt))
        if gp_id: cur.execute("UPDATE gate_passes SET status='COMPLETED' WHERE id=?", (gp_id,))
        cur.execute("INSERT OR IGNORE INTO parties (name, opening_bal) VALUES (?, 0)", (party,))
        if b_type == 'PURCHASE':
            post(cur, dt, iso_dt, bno, 'PURCHASE', 'Credit Bill', 'Scrap Purchases', '', f"Purchase #{bno} ({total_net_kg:.1f}kg) - {party}", tot, 0)
            post(cur, dt, iso_dt, bno, 'PURCHASE', 'Credit Bill', 'Accounts Payable', party, f"Purchase Bill #{bno} (Gaari: {veh})", 0, tot)
            if paid > 0:
                post(cur, dt, iso_dt, bno, 'PAYMENT', pay_mode, 'Accounts Payable', party, f"Bill Adaigi via {pay_mode} (#{bno})", paid, 0)
                post(cur, dt, iso_dt, bno, 'PAYMENT', pay_mode, pay_mode, '', f"Paid to {party} (#{bno})", 0, paid)
        else:
            post(cur, dt, iso_dt, bno, 'SALE', 'Credit Bill', 'Accounts Receivable', party, f"Sale Bill #{bno} (Gaari: {veh})", tot, 0)
            post(cur, dt, iso_dt, bno, 'SALE', 'Credit Bill', 'Scrap Sales', '', f"Sale #{bno} ({total_net_kg:.1f}kg) - {party}", 0, tot)
            if paid > 0:
                post(cur, dt, iso_dt, bno, 'RECEIPT', pay_mode, pay_mode, '', f"Recv from {party} (#{bno})", paid, 0)
                post(cur, dt, iso_dt, bno, 'RECEIPT', pay_mode, 'Accounts Receivable', party, f"Bill Wasooli via {pay_mode} (#{bno})", 0, paid)
        c.commit(); c.close()
        return redirect(url_for('print_bill', bill_id=bid))

    gp_data = c.execute("SELECT * FROM gate_passes WHERE id=?", (request.args.get('gp_id'),)).fetchone() if request.args.get('gp_id') else None
    q, d1, d2 = request.args.get('q', '').strip(), request.args.get('d1', ''), request.args.get('d2', '')
    sql, params = "SELECT * FROM bills WHERE 1=1", []
    if q: sql += " AND (party_name LIKE ? OR bill_no LIKE ? OR vehicle_no LIKE ?)"; params.extend([f"%{q}%", f"%{q}%", f"%{q}%"])
    if d1: sql += " AND iso_date >= ?"; params.append(d1)
    if d2: sql += " AND iso_date <= ?"; params.append(d2)
    bills = c.execute(sql + " ORDER BY id DESC LIMIT 40", params).fetchall()
    parties = c.execute("SELECT name FROM parties ORDER BY name").fetchall()
    pay_accs = c.execute("SELECT name FROM accounts WHERE sub_type IN ('CASH','BANK')").fetchall()
    inv_items = c.execute("SELECT * FROM inventory_items ORDER BY name").fetchall()
    c.close()
    return render_template('index.html', page='billing', parties=parties, pay_accs=pay_accs, bills=bills, q=q, d1=d1, d2=d2, gp_data=gp_data, inv_items=inv_items, today=datetime.now().strftime('%Y-%m-%d'))

@app.route('/delete_bill/<int:bill_id>')
@admin_required
def delete_bill(bill_id):
    """Bill delete nahi hota — reversal entries post hoti hain (audit trail barqarar)."""
    c = get_db()
    b = c.execute("SELECT * FROM bills WHERE id=?", (bill_id,)).fetchone()
    if b and (b['status'] or 'ACTIVE') != 'CANCELLED':
        cur = c.cursor()
        dt, iso = now_parts()
        rref = 'REV-' + b['bill_no']
        for e in cur.execute("SELECT * FROM ledger_entries WHERE ref_no=?", (b['bill_no'],)).fetchall():
            post(cur, dt, iso, rref, 'REVERSAL', e['pay_method'], e['account_name'], e['party_name'], f"REVERSAL of #{b['bill_no']}: {e['description']}", e['credit'], e['debit'])
        cur.execute("UPDATE bills SET status='CANCELLED' WHERE id=?", (bill_id,))
        c.commit()
        flash(f"Bill #{b['bill_no']} cancel ho gaya. Reversal entries post ho gayi hain (record mehfooz hai).")
    c.close()
    return redirect(url_for('billing'))

@app.route('/print/<int:bill_id>')
def print_bill(bill_id):
    if not session.get('role'): return redirect(url_for('login'))
    c = get_db()
    b = c.execute("SELECT * FROM bills WHERE id=?", (bill_id,)).fetchone()
    items = c.execute("SELECT * FROM bill_items WHERE bill_id=?", (bill_id,)).fetchall()
    p = c.execute("SELECT * FROM parties WHERE name=?", (b['party_name'],)).fetchone()
    s = c.execute("SELECT * FROM settings WHERE id=1").fetchone()
    has_logo = os.path.exists(os.path.join('static', 'logo.png'))
    c.close()
    return render_template('index.html', page='print_bill', bill=b, items=items, party=p, settings=s, has_logo=has_logo)

@app.route('/print_voucher/<ref_no>')
def print_voucher(ref_no):
    if not session.get('role'): return redirect(url_for('login'))
    c = get_db()
    entries = c.execute("SELECT * FROM ledger_entries WHERE ref_no=?", (ref_no,)).fetchall()
    p_entry = next((e for e in entries if e['party_name']), entries[0])
    party_bal = get_party_balance(c, p_entry['party_name']) if p_entry['party_name'] else 0
    s = c.execute("SELECT * FROM settings WHERE id=1").fetchone()
    has_logo = os.path.exists(os.path.join('static', 'logo.png'))
    c.close()
    return render_template('index.html', page='print_voucher', entry=p_entry, party_bal=party_bal, settings=s, has_logo=has_logo)

@app.route('/parties', methods=['GET', 'POST'])
@admin_required
def parties():
    if not session.get('role'): return redirect(url_for('login'))
    c = get_db()
    if request.method == 'POST':
        f = request.form
        ob = -abs(float(f['opening_bal'] or 0)) if f['ob_type'] == 'PAYABLE' else float(f['opening_bal'] or 0)
        c.execute("INSERT OR IGNORE INTO parties (name, phone, address, opening_bal) VALUES (?,?,?,?)", (f['name'].strip(), f['phone'], f['address'], ob))
        c.commit()
        flash("Party Account Add Ho Gaya!")
    plist = [{'id': p['id'], 'name': p['name'], 'phone': p['phone'], 'address': p['address'], 'balance': get_party_balance(c, p['name'])} for p in c.execute("SELECT * FROM parties ORDER BY name").fetchall()]
    c.close()
    return render_template('index.html', page='parties', parties=plist)

@app.route('/party/<path:name>')
@admin_required
def party_ledger(name):
    if not session.get('role'): return redirect(url_for('login'))
    c = get_db()
    p = c.execute("SELECT * FROM parties WHERE name=?", (name,)).fetchone()
    entries = c.execute("SELECT * FROM ledger_entries WHERE party_name=? ORDER BY id ASC", (name,)).fetchall()
    bills = c.execute("SELECT * FROM bills WHERE party_name=? ORDER BY id DESC", (name,)).fetchall()
    bill_details = [{'bill': b, 'items': c.execute("SELECT * FROM bill_items WHERE bill_id=?", (b['id'],)).fetchall()} for b in bills]
    s = c.execute("SELECT * FROM settings WHERE id=1").fetchone()
    cur_bal = get_party_balance(c, name)
    has_logo = os.path.exists(os.path.join('static', 'logo.png'))
    c.close()
    return render_template('index.html', page='party_ledger', party=p, entries=entries, bill_details=bill_details, cur_bal=cur_bal, settings=s, has_logo=has_logo)


@app.route('/voucher', methods=['GET', 'POST'])
@admin_required
def voucher():
    c = get_db()
    if request.method == 'POST':
        f = request.form
        dt, iso_dt = now_parts(f.get('v_date'))
        n = datetime.now()
        ref = "VCH-" + n.strftime("%y%m%d%H%M%S") + f"{n.microsecond // 1000:03d}"
        try: amt = round(float(f['amount']), 2)
        except ValueError: amt = 0
        desc, vtype, mode = f['description'], f['v_type'], f.get('pay_method', 'Cash')
        if amt <= 0:
            flash("❌ Raqam 0 se zyada honi chahiye."); c.close(); return redirect(url_for('voucher'))
        cur = c.cursor()
        if vtype == 'CAPITAL':
            post(cur, dt, iso_dt, ref, 'CAPITAL', mode, f['account_name'], '', f"Capital Invested ({mode}): {desc}", amt, 0)
            post(cur, dt, iso_dt, ref, 'CAPITAL', mode, 'Owner Capital', '', f"Owner Capital Added: {desc}", 0, amt)
            flash("Owner Capital Entry Save Ho Gayi!")
        elif vtype == 'PARTY_IN':
            post(cur, dt, iso_dt, ref, 'RECEIPT', mode, f['account_name'], '', f"Recv from {f['party_name']} ({mode}): {desc}", amt, 0)
            post(cur, dt, iso_dt, ref, 'RECEIPT', mode, 'Accounts Receivable', f['party_name'], f"Wasooli via {f['account_name']} [{mode}]: {desc}", 0, amt)
            c.commit(); c.close(); return redirect(url_for('print_voucher', ref_no=ref))
        elif vtype == 'PARTY_OUT':
            post(cur, dt, iso_dt, ref, 'PAYMENT', mode, 'Accounts Payable', f['party_name'], f"Adaigi via {f['account_name']} [{mode}]: {desc}", amt, 0)
            post(cur, dt, iso_dt, ref, 'PAYMENT', mode, f['account_name'], '', f"Paid to {f['party_name']} ({mode}): {desc}", 0, amt)
            c.commit(); c.close(); return redirect(url_for('print_voucher', ref_no=ref))
        else:
            if f['dr_account'] == f['cr_account']:
                flash("❌ Debit aur Credit account alag hone chahiye."); c.close(); return redirect(url_for('voucher'))
            post(cur, dt, iso_dt, ref, 'JOURNAL', mode, f['dr_account'], '', desc, amt, 0)
            post(cur, dt, iso_dt, ref, 'JOURNAL', mode, f['cr_account'], '', desc, 0, amt)
            flash("General Journal Entry Save Ho Gayi!")
        c.commit()
    parties, accs, entries = c.execute("SELECT name FROM parties ORDER BY name").fetchall(), c.execute("SELECT name FROM accounts ORDER BY name").fetchall(), c.execute("SELECT * FROM ledger_entries ORDER BY id DESC LIMIT 35").fetchall()
    c.close()
    return render_template('index.html', page='voucher', parties=parties, accs=accs, entries=entries, today=datetime.now().strftime('%Y-%m-%d'))

@app.route('/accounts', methods=['GET', 'POST'])
def accounts():
    if session.get('role') != 'ADMIN': return redirect(url_for('gatepass'))
    c = get_db()
    if request.method == 'POST':
        f = request.form
        c.execute("INSERT OR IGNORE INTO accounts (name, category, sub_type, opening_bal) VALUES (?,?,?,?)", (f['name'].strip(), f['category'], f['sub_type'], float(f['opening_bal'] or 0)))
        c.commit(); flash("Naya Account Ledger Ban Gaya!")
    alist = [{'id': a['id'], 'name': a['name'], 'category': a['category'], 'sub_type': a['sub_type'], 'balance': get_acc_balance(c, a['name'])} for a in c.execute("SELECT * FROM accounts ORDER BY category, name").fetchall()]
    c.close()
    return render_template('index.html', page='accounts', accounts=alist)

@app.route('/cash_bank')
def cash_bank():
    if session.get('role') != 'ADMIN': return redirect(url_for('gatepass'))
    c = get_db()
    cash_entries, cash_bal = c.execute("SELECT * FROM ledger_entries WHERE account_name='Cash in Hand' ORDER BY id DESC").fetchall(), get_acc_balance(c, 'Cash in Hand')
    bank_data = [{'name': b['name'], 'balance': get_acc_balance(c, b['name']), 'entries': c.execute("SELECT * FROM ledger_entries WHERE account_name=? ORDER BY id DESC", (b['name'],)).fetchall()} for b in c.execute("SELECT name FROM accounts WHERE sub_type='BANK'").fetchall()]
    c.close()
    return render_template('index.html', page='cash_bank', cash_entries=cash_entries, cash_bal=cash_bal, bank_data=bank_data)

@app.route('/reports')
def reports():
    if session.get('role') != 'ADMIN': return redirect(url_for('gatepass'))
    c = get_db()
    stock, stock_val = get_stock_valuation(c)
    incomes = [{'name': a['name'], 'bal': get_acc_balance(c, a['name'])} for a in c.execute("SELECT name FROM accounts WHERE category='INCOME'").fetchall()]
    expenses = [{'name': a['name'], 'bal': get_acc_balance(c, a['name'])} for a in c.execute("SELECT name FROM accounts WHERE category='EXPENSE'").fetchall()]
    tot_inc, tot_exp = sum(i['bal'] for i in incomes) + stock_val, sum(e['bal'] for e in expenses)
    net_profit = tot_inc - tot_exp
    assets = [{'name': a['name'], 'bal': get_acc_balance(c, a['name'])} for a in c.execute("SELECT name FROM accounts WHERE category='ASSET'").fetchall()]
    if stock_val > 0: assets.append({'name': 'Closing Godam Stock (Inventory)', 'bal': stock_val})
    liabilities = [{'name': a['name'], 'bal': get_acc_balance(c, a['name'])} for a in c.execute("SELECT name FROM accounts WHERE category='LIABILITY'").fetchall()]
    equities = [{'name': a['name'], 'bal': get_acc_balance(c, a['name'])} for a in c.execute("SELECT name FROM accounts WHERE category='EQUITY'").fetchall()]
    parties = c.execute("SELECT name FROM parties").fetchall()
    tot_rec = sum(get_party_balance(c, p['name']) for p in parties if get_party_balance(c, p['name']) > 0)
    tot_pay = sum(abs(get_party_balance(c, p['name'])) for p in parties if get_party_balance(c, p['name']) < 0)
    if tot_rec > 0: assets.append({'name': 'Parties Receivables (Lene)', 'bal': tot_rec})
    if tot_pay > 0: liabilities.append({'name': 'Parties Payables (Dene)', 'bal': tot_pay})
    equities.append({'name': 'Current Net Profit / (Loss)', 'bal': net_profit})
    diff = round(sum(a['bal'] for a in assets) - sum(l['bal'] for l in liabilities) - sum(e['bal'] for e in equities), 2)
    if abs(diff) >= 1: equities.append({'name': 'Opening Balance Equity (opening entries ka farq)', 'bal': diff})
    s = c.execute("SELECT * FROM settings WHERE id=1").fetchone()
    has_logo = os.path.exists(os.path.join('static', 'logo.png'))
    c.close()
    return render_template('index.html', page='reports', incomes=incomes, stock_val=stock_val, expenses=expenses, tot_inc=tot_inc, tot_exp=tot_exp, net_profit=net_profit, assets=assets, liabilities=liabilities, equities=equities, tot_assets=sum(a['bal'] for a in assets), tot_liab_eq=sum(l['bal'] for l in liabilities)+sum(e['bal'] for e in equities), stock=stock, settings=s, has_logo=has_logo)

@app.route('/sauda_cheques', methods=['GET', 'POST'])
@admin_required
def sauda_cheques():
    if not session.get('role'): return redirect(url_for('login'))
    c = get_db()
    if request.method == 'POST':
        f = request.form
        if f['action'] == 'sauda':
            c.execute("INSERT INTO saudas (date,type,party_name,item_name,total_mann,rate) VALUES (?,?,?,?,?,?)", (datetime.now().strftime("%d-%m-%Y"), f['type'], f['party_name'], f['item_name'], float(f['total_mann']), float(f['rate'])))
            flash("Sauda Contract Save Ho Gaya!")
        elif f['action'] == 'update_sauda':
            c.execute("UPDATE saudas SET delivered_mann = delivered_mann + ? WHERE id=?", (float(f['add_mann']), int(f['sid'])))
            flash("Sauda Delivery Update Ho Gayi!")
        elif f['action'] == 'cheque':
            c.execute("INSERT INTO cheques (date,due_date,type,party_name,bank_name,cheque_no,amount) VALUES (?,?,?,?,?,?,?)", (datetime.now().strftime("%d-%m-%Y"), f['due_date'], f['type'], f['party_name'], f['bank_name'], f['cheque_no'], float(f['amount'])))
            flash("Cheque Record Add Ho Gaya!")
        c.commit()
    cid, post_it = request.args.get('clear_id') or request.args.get('clear_post_id'), bool(request.args.get('clear_post_id'))
    if cid:
        ch = c.execute("SELECT * FROM cheques WHERE id=? AND status='PENDING'", (int(cid),)).fetchone()
        if ch:
            c.execute("UPDATE cheques SET status='CLEARED' WHERE id=?", (ch['id'],))
            if post_it:
                bank = c.execute("SELECT name FROM accounts WHERE sub_type='BANK' ORDER BY id LIMIT 1").fetchone()
                bank = bank['name'] if bank else 'Cash in Hand'
                cur = c.cursor(); dt, iso = now_parts(); ref = f"CHQ-{ch['cheque_no']}-{ch['id']}"
                d = f"Cheque #{ch['cheque_no']} ({ch['bank_name']}) cleared - {ch['party_name']}"
                cur.execute("INSERT OR IGNORE INTO parties (name, opening_bal) VALUES (?, 0)", (ch['party_name'],))
                if ch['type'] == 'RECEIVED':
                    post(cur, dt, iso, ref, 'RECEIPT', 'Cheque', bank, '', d, ch['amount'], 0)
                    post(cur, dt, iso, ref, 'RECEIPT', 'Cheque', 'Accounts Receivable', ch['party_name'], d, 0, ch['amount'])
                else:
                    post(cur, dt, iso, ref, 'PAYMENT', 'Cheque', 'Accounts Payable', ch['party_name'], d, ch['amount'], 0)
                    post(cur, dt, iso, ref, 'PAYMENT', 'Cheque', bank, '', d, 0, ch['amount'])
            c.commit(); flash("Cheque Cleared!" + (" Ledger entry post ho gayi." if post_it else " (sirf register mein)"))
    saudas, chqs, parties = c.execute("SELECT * FROM saudas ORDER BY id DESC").fetchall(), c.execute("SELECT * FROM cheques ORDER BY status DESC, due_date ASC").fetchall(), c.execute("SELECT name FROM parties ORDER BY name").fetchall()
    c.close()
    return render_template('index.html', page='sauda_cheques', saudas=saudas, cheques=chqs, parties=parties)

@app.route('/settings', methods=['GET', 'POST'])
@admin_required
def settings():
    c = get_db()
    if request.method == 'POST':
        f = request.form
        logo = request.files.get('logo_file')
        if logo and logo.filename: logo.save(os.path.join('static', 'logo.png'))
        cur_s = c.execute("SELECT * FROM settings WHERE id=1").fetchone()
        ap = generate_password_hash(f['admin_pass']) if f.get('admin_pass', '').strip() else cur_s['admin_pass']
        op = generate_password_hash(f['op_pass']) if f.get('op_pass', '').strip() else cur_s['op_pass']
        c.execute("UPDATE settings SET shop_name=?, address=?, phone=?, gmail=?, print_header=?, admin_user=?, admin_pass=?, op_user=?, op_pass=? WHERE id=1", (f['shop_name'], f['address'], f['phone'], f['gmail'], int(f['print_header']), f['admin_user'], ap, f['op_user'], op))
        c.commit(); flash("Settings, Gmail aur Logo Update Ho Gaya!"); session.pop('pw_warned', None)
    s = c.execute("SELECT * FROM settings WHERE id=1").fetchone()
    has_logo = os.path.exists(os.path.join('static', 'logo.png'))
    c.close()
    return render_template('index.html', page='settings', settings=s, lan_ip=get_ip(), has_logo=has_logo)

@app.route('/backup')
@admin_required
def backup():
    bf = f"Backups/tycoon_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    shutil.copy2(DB, bf); flash(f"Full Backup Saved: {bf}")
    return redirect(url_for('dashboard'))

@app.route('/trial_balance')
@admin_required
def trial_balance():
    c = get_db()
    rows = []
    for a in c.execute("SELECT * FROM accounts ORDER BY category, name").fetchall():
        r = c.execute("SELECT COALESCE(SUM(debit),0) d, COALESCE(SUM(credit),0) cr FROM ledger_entries WHERE account_name=?", (a['name'],)).fetchone()
        op = a['opening_bal'] if a['category'] in ('ASSET', 'EXPENSE') else -a['opening_bal']
        net = op + r['d'] - r['cr']
        rows.append({'name': a['name'], 'cat': a['category'], 'dr': net if net > 0 else 0, 'cr': -net if net < 0 else 0})
    rec = pay = 0
    for p in c.execute("SELECT name FROM parties").fetchall():
        b = get_party_balance(c, p['name'])
        if b > 0: rec += b
        else: pay += -b
    rows.append({'name': 'Parties Receivable (Debtors)', 'cat': 'ASSET', 'dr': rec, 'cr': 0})
    rows.append({'name': 'Parties Payable (Creditors)', 'cat': 'LIABILITY', 'dr': 0, 'cr': pay})
    tot_dr, tot_cr = sum(r['dr'] for r in rows), sum(r['cr'] for r in rows)
    bad = c.execute("SELECT ref_no, ROUND(SUM(debit),2) d, ROUND(SUM(credit),2) cr FROM ledger_entries GROUP BY ref_no HAVING ABS(SUM(debit)-SUM(credit))>0.5").fetchall()
    orphans = c.execute("SELECT DISTINCT account_name FROM ledger_entries WHERE account_name NOT IN (SELECT name FROM accounts) AND account_name NOT IN ('Accounts Receivable','Accounts Payable')").fetchall()
    s = c.execute("SELECT * FROM settings WHERE id=1").fetchone()
    c.close()
    return render_template('index.html', page='trial_balance', rows=rows, tot_dr=tot_dr, tot_cr=tot_cr, diff=round(tot_dr - tot_cr, 2), bad=bad, orphans=orphans, settings=s)

@app.route('/manifest.json')
def manifest():
    return jsonify({"name": "Scrap ERP Platinum", "short_name": "Scrap ERP", "start_url": "/", "display": "standalone", "background_color": "#0a1020", "theme_color": "#0a1020",
                    "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"}, {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]})

@app.route('/sw.js')
def sw():
    js = """const C='scraperp-v1';
self.addEventListener('install',e=>{e.waitUntil(caches.open(C).then(c=>c.addAll(['/offline'])));self.skipWaiting()});
self.addEventListener('activate',e=>e.waitUntil(clients.claim()));
self.addEventListener('fetch',e=>{if(e.request.method==='GET'&&e.request.mode==='navigate'){e.respondWith(fetch(e.request).catch(()=>caches.match('/offline')))}});"""
    r = make_response(js); r.headers['Content-Type'] = 'application/javascript'; r.headers['Cache-Control'] = 'no-cache'
    return r

@app.route('/offline')
def offline():
    return "<body style='font-family:sans-serif;background:#0a1020;color:#fff;display:flex;align-items:center;justify-content:center;height:100vh;text-align:center'><div><h2>📡 Server se connection nahi</h2><p>PC on hai aur WiFi / Tailscale connected hai? Phir page refresh karein.</p></div></body>"

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)