from flask import Flask, render_template, request, redirect, session, url_for, jsonify
from werkzeug.security import check_password_hash
from werkzeug.security import generate_password_hash
from config import get_db_connection
import json
from datetime import date, timedelta
from functools import wraps

app = Flask(__name__)
app.secret_key = "super_secret_key"



def role_required(roles):

    def decorator(f):

        @wraps(f)
        def wrapper(*args, **kwargs):

            if 'user_role' not in session:
                return redirect('/')

            if session['user_role'] not in roles:

                if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                    return jsonify({"error":"no_access"}), 403

                return render_template("403.html"), 403

            return f(*args, **kwargs)

        return wrapper

    return decorator

def get_product_stock(cur, product_id):

    cur.execute("""
        SELECT COALESCE(SUM(
            CASE
                WHEN operation_type='IN' THEN quantity
                WHEN operation_type='OUT' THEN -quantity
            END
        ),0)
        FROM stock_operations
        WHERE product_id=%s
    """,(product_id,))

    return float(cur.fetchone()[0])

@app.route('/')
def login_page():
    return render_template('login.html')

@app.route('/login', methods=['POST'])
def login():

    login = request.form['login']
    password = request.form['password']

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT id, password_hash, role, must_change_password
        FROM users
        WHERE login=%s AND is_active=TRUE
    """,(login,))

    user = cur.fetchone()

    cur.close()
    conn.close()

    if not user or not check_password_hash(user[1], password):
        return render_template("login.html", error="Неверный логин или пароль")

    session['user_id'] = user[0]
    session['user_role'] = user[2]

    if user[3]:
        return redirect("/change_password")

    return redirect("/dashboard")

@app.route('/change_password')
def change_password():
    return render_template("change_password.html")

@app.route('/save_new_password', methods=['POST'])
def save_new_password():

    from werkzeug.security import generate_password_hash

    new_pass = request.form['password']

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        UPDATE users
        SET password_hash=%s,
            must_change_password=FALSE
        WHERE id=%s
    """,(generate_password_hash(new_pass), session['user_id']))

    conn.commit()
    cur.close()
    conn.close()

    return redirect("/dashboard")

@app.route('/dashboard')
@role_required(['administrator','director','manager','worker'])
def dashboard():

    if 'user_id' not in session:
        return redirect('/')

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
    SELECT
        COUNT(*) FILTER (WHERE stage_id != 6),
        COUNT(*) FILTER (WHERE stage_id = 5),
        COUNT(*) FILTER (WHERE stage_id = 3),
        COUNT(*) FILTER (WHERE stage_id = 7)
        FROM eurocubes
    """)
    cubes = cur.fetchone()

    total_cubes = cubes[0] or 0
    clean_cubes = cubes[1] or 0
    repair_cubes = cubes[2] or 0
    defect_cubes = cubes[3] or 0

    cur.execute("""
        SELECT
            COALESCE(SUM(CASE WHEN type='income' THEN amount END),0),
            COALESCE(SUM(CASE WHEN type='expense' THEN amount END),0)
        FROM finance_transactions
        WHERE DATE_TRUNC('month', created_at)=DATE_TRUNC('month', CURRENT_DATE)
    """)

    inc, exp = cur.fetchone()
    month_profit = float(inc) - float(exp)

    cur.execute("""
        SELECT
            p.name,
            COALESCE(SUM(
                CASE
                    WHEN so.operation_type='IN' THEN so.quantity
                    WHEN so.operation_type='OUT' THEN -so.quantity
                END
            ),0) as qty
        FROM products p
        LEFT JOIN stock_operations so ON so.product_id=p.id
        GROUP BY p.name
        ORDER BY p.name
    """)

    products_stock = cur.fetchall()

    cur.execute("""
        SELECT
            EXTRACT(DAY FROM operation_date),
            SUM(quantity)
        FROM stock_operations
        WHERE operation_type='OUT'
        AND DATE_TRUNC('month', operation_date)=DATE_TRUNC('month', CURRENT_DATE)
        GROUP BY 1
        ORDER BY 1
    """)

    sales = cur.fetchall()

    sales_labels = [str(int(r[0])) for r in sales]
    sales_values = [float(r[1]) for r in sales]

    cur.close()
    conn.close()

    return render_template(
        'dashboard.html',
        total_cubes=total_cubes,
        clean_cubes=clean_cubes,
        repair_cubes=repair_cubes,
        defect_cubes=defect_cubes,
        month_profit=round(month_profit,2),
        products_stock=products_stock,
        sales_labels=json.dumps(sales_labels),
        sales_values=json.dumps(sales_values)
    )

@app.route('/stock')
@role_required(['administrator','director','manager'])
def stock():

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT so.id, p.name, so.operation_type,
            so.quantity, so.amount,
            so.operation_date
        FROM stock_operations so
        JOIN products p ON p.id = so.product_id
        ORDER BY so.operation_date DESC
    """)

    operations = cur.fetchall()

    cur.execute("SELECT id, name FROM products")
    products = cur.fetchall()

    cur.close()
    conn.close()

    return render_template(
        'stock.html',
        operations=operations,
        products=products
    )

@app.route('/add_income', methods=['POST'])
def add_income():

    product_id = int(request.form['product_id'])
    qty = int(float(request.form['quantity']))  
    amount = float(request.form['amount'])
    date = request.form['date']

    if qty <= 0:
        return jsonify({"status":"error","message":"Количество должно быть больше 0"})

    if amount <= 0:
        return jsonify({"status":"error","message":"Сумма должна быть больше 0"})

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO stock_operations
        (product_id, user_id, operation_type, quantity, amount, operation_date)
        VALUES (%s,%s,'IN',%s,%s,%s)
        RETURNING id
    """, (product_id, session['user_id'], qty, amount, date))

    op_id = cur.fetchone()[0]

    cur.execute("""
        INSERT INTO finance_transactions(title, amount, type, stock_operation_id)
        VALUES ('Закупка товара', %s, 'expense', %s)
    """, (amount, op_id))
    cur.execute("SELECT name FROM products WHERE id=%s", (product_id,))
    name = cur.fetchone()[0]

    if name == 'Еврокуб':
        for _ in range(qty):
            cur.execute("""
                INSERT INTO eurocubes(code, stage_id)
                VALUES (gen_random_uuid()::text, 1)
            """)

    conn.commit()
    cur.close()
    conn.close()

    return redirect('/stock')


@app.route('/add_outcome', methods=['POST'])
def add_outcome():

    product_id = int(request.form['product_id'])
    qty = int(float(request.form['quantity']))
    amount = float(request.form['amount'])
    date = request.form['date']
    sell_type = request.form.get('sell_type','normal')
    discount_percent = float(request.form.get('discount_percent') or 0)

    if qty <= 0:
        return jsonify({"status":"error","message":"Количество должно быть больше 0"})

    if amount <= 0:
        return jsonify({"status":"error","message":"Сумма должна быть больше 0"})

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT name FROM products WHERE id=%s", (product_id,))
    name = cur.fetchone()[0]

    # ===== ЕСЛИ ЭТО ЕВРОКУБ =====
    if name == 'Еврокуб':

        # ---------- ПРОДАЖА БРАКА ----------
        if sell_type == 'defect':

            cur.execute("""
                SELECT COUNT(*)
                FROM eurocubes
                WHERE stage_id = 7
            """)
            defect_stock = cur.fetchone()[0]

            if defect_stock < qty:
                cur.close()
                conn.close()
                return jsonify({
                    "status":"error",
                    "message":"Недостаточно брака на складе"
                })

            if discount_percent < 0 or discount_percent > 100:
                return jsonify({
                    "status":"error",
                    "message":"Скидка должна быть от 0 до 100%"
                })

            amount = amount * (1 - discount_percent/100)

            cur.execute("""
                SELECT id
                FROM eurocubes
                WHERE stage_id = 7
                LIMIT %s
            """,(qty,))

        # ---------- ОБЫЧНАЯ ПРОДАЖА ----------
        else:

            cur.execute("""
                SELECT COUNT(*)
                FROM eurocubes
                WHERE stage_id = 5
            """)
            ready = cur.fetchone()[0]

            if ready < qty:
                cur.close()
                conn.close()
                return jsonify({
                    "status":"error",
                    "message":"Недостаточно готовых кубов"
                })

            cur.execute("""
                SELECT id
                FROM eurocubes
                WHERE stage_id = 5
                LIMIT %s
            """,(qty,))

        cubes = cur.fetchall()

        for c in cubes:
            cur.execute("""
                UPDATE eurocubes
                SET stage_id = 6,
                    sold_at = NOW()
                WHERE id=%s
            """,(c[0],))

    else:
        # ===== ОБЫЧНЫЕ ТОВАРЫ =====
        stock = get_product_stock(cur, product_id)

        if stock < qty:
            cur.close()
            conn.close()
            return jsonify({
                "status":"error",
                "message":"Недостаточно товара на складе"
            })

    # ===== запись операции =====
    cur.execute("""
        INSERT INTO stock_operations
        (product_id,user_id,operation_type,quantity,amount,operation_date,sell_type,discount_percent)
        VALUES (%s,%s,'OUT',%s,%s,%s,%s,%s)
        RETURNING id
    """,(product_id,session['user_id'],qty,amount,date,sell_type,discount_percent))

    op_id = cur.fetchone()[0]

    # ===== запись в финансы =====
    title = 'Продажа брака' if sell_type=='defect' else 'Продажа товара'

    cur.execute("""
        INSERT INTO finance_transactions(title,amount,type,stock_operation_id)
        VALUES (%s,%s,'income',%s)
    """,(title,amount,op_id))

    conn.commit()
    cur.close()
    conn.close()

    return jsonify({"status":"ok"})

@app.route('/operations')
@role_required(['administrator','director','manager','worker'])
def operations():

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT stage_id, COUNT(*)
        FROM eurocubes
        WHERE stage_id IN (1,2,3,4,5,7)
        GROUP BY stage_id
    """)
    data = {row[0]: row[1] for row in cur.fetchall()}

    counts = {
        "clean": data.get(5, 0),
        "dirty": data.get(1, 0),
        "wash": data.get(2, 0),
        "dry": data.get(4, 0),
        "repair": data.get(3, 0),
        "defect": data.get(7, 0)
    }

    cur.execute("""
        SELECT COUNT(*),
            TO_CHAR(moved_at,'DD.MM.YYYY'),
            ps.name
        FROM eurocube_stage_history h
        JOIN production_stages ps ON ps.id=h.to_stage_id
        GROUP BY 2,3
        ORDER BY 2 DESC
        LIMIT 20
    """)

    log = cur.fetchall()

    cur.close()
    conn.close()

    return render_template(
        "operations.html",
        counts=counts,
        log=log
    )

@app.route('/move_cubes', methods=['POST'])
def move_cubes():

    from_status = int(request.form['from'])
    to_status = int(request.form['to'])
    qty = int(request.form['qty'])

    if qty <= 0:
        return jsonify({"status":"error","message":"Количество должно быть больше 0"})

    allowed = {
        1:2,
        2:3,
        3:4,
        4:5
    }

    if to_status != 7:
        if allowed.get(from_status) != to_status:
            return jsonify({"status":"error","message":"Неверный переход стадии"})

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT id
        FROM eurocubes
        WHERE stage_id=%s
        LIMIT %s
    """,(from_status, qty))

    cubes = cur.fetchall()

    if len(cubes) < qty:
        cur.close()
        conn.close()
        return jsonify({"status":"error","message":"Недостаточно кубов на стадии"})

    cube_ids = [c[0] for c in cubes]

    cur.execute("""
        UPDATE eurocubes
        SET stage_id=%s
        WHERE id = ANY(%s)
    """,(to_status, cube_ids))

    for cid in cube_ids:
        cur.execute("""
            INSERT INTO eurocube_stage_history
            (eurocube_id,from_stage_id,to_stage_id,user_id)
            VALUES (%s,%s,%s,%s)
        """,(cid,from_status,to_status,session['user_id']))

    conn.commit()
    cur.close()
    conn.close()

    return jsonify({"status":"ok"})

@app.route('/api/status_counts')
def api_status_counts():

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT stage_id, COUNT(*)
        FROM eurocubes
        WHERE stage_id IN (1,2,3,4,5,7)
        GROUP BY stage_id
    """)

    data = {row[0]: row[1] for row in cur.fetchall()}

    cur.execute("""
        SELECT COUNT(*),
            TO_CHAR(moved_at,'DD.MM.YYYY'),
            ps.name
        FROM eurocube_stage_history h
        JOIN production_stages ps ON ps.id=h.to_stage_id
        GROUP BY 2,3
        ORDER BY 2 DESC
        LIMIT 20
    """)

    log = cur.fetchall()

    cur.close()
    conn.close()

    return jsonify({
        "clean": data.get(5, 0),
        "dirty": data.get(1, 0),
        "wash": data.get(2, 0),
        "dry": data.get(4, 0),
        "repair": data.get(3, 0),
        "defect": data.get(7, 0),
        "log": log
    })

@app.route('/api/ready_count')
def api_ready_count():

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT COUNT(*)
        FROM eurocubes
        WHERE stage_id = 4
    """)

    ready = cur.fetchone()[0]

    cur.close()
    conn.close()

    return jsonify({
        "status": "ok",
        "ready": int(ready)
    })

@app.route('/defect_cubes', methods=['POST'])
def defect_cubes():

    stage = int(request.form['stage'])
    qty = int(request.form['qty'])

    if qty <= 0:
        return jsonify({"status":"error","message":"Количество должно быть больше 0"})

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT COUNT(*)
        FROM eurocubes
        WHERE stage_id = %s
    """,(stage,))

    available = cur.fetchone()[0]

    if available < qty:
        cur.close()
        conn.close()
        return jsonify({
            "status":"error",
            "message":f"На выбранной стадии только {available} кубов"
        })

    cur.execute("""
        SELECT id
        FROM eurocubes
        WHERE stage_id=%s
        LIMIT %s
    """,(stage,qty))

    cubes = cur.fetchall()

    cube_ids = [c[0] for c in cubes]

    cur.execute("""
        UPDATE eurocubes
        SET stage_id = 7
        WHERE id = ANY(%s)
    """,(cube_ids,))

    for cid in cube_ids:
        cur.execute("""
            INSERT INTO eurocube_stage_history
            (eurocube_id,from_stage_id,to_stage_id,user_id)
            VALUES (%s,%s,7,%s)
        """,(cid,stage,session['user_id']))

    conn.commit()
    cur.close()
    conn.close()

    return jsonify({"status":"ok"})

@app.route('/finance')
@role_required(['administrator','director','manager'])
def finance():
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT id,
            title,
            amount,
            type,
            TO_CHAR(created_at,'DD.MM.YYYY') as date
        FROM finance_transactions
        ORDER BY id DESC
    """)
    items = cur.fetchall()

    cur.execute("SELECT COALESCE(SUM(amount),0) FROM finance_transactions WHERE type='income'")
    income = cur.fetchone()[0]

    cur.execute("SELECT COALESCE(SUM(amount),0) FROM finance_transactions WHERE type='expense'")
    expense = cur.fetchone()[0]

    profit = income - expense

    cur.close()
    conn.close()

    return render_template(
        'finance.html',
        items=items,
        income=income,
        expense=expense,
        profit=profit
    )

@app.route('/finance_period')
def finance_period():
    date_from = request.args.get('from')
    date_to = request.args.get('to')

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT
            COALESCE(SUM(CASE WHEN type='income' THEN amount END),0),
            COALESCE(SUM(CASE WHEN type='expense' THEN amount END),0)
        FROM finance_transactions
        WHERE created_at BETWEEN %s AND %s
    """, (date_from, date_to))

    res = cur.fetchone()
    cur.close()
    conn.close()

    profit = float(res[0]) - float(res[1])

    return {"profit": profit}

@app.route('/add_finance', methods=['POST'])
def add_finance():

    title = request.form['title']
    amount = request.form['amount']
    type_ = request.form['type']

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO finance_transactions(title, amount, type)
        VALUES (%s,%s,%s)
    """, (title, amount, type_))

    conn.commit()
    cur.close()
    conn.close()

    return redirect('/finance')


@app.route('/delete_finance/<int:id>', methods=['POST'])
def delete_finance(id):

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("DELETE FROM finance_transactions WHERE id=%s", (id,))
    conn.commit()

    cur.close()
    conn.close()

    return redirect('/finance')

@app.route('/reports')
@role_required(['administrator','director','manager'])
def reports():
    return render_template('reports.html')

@app.route('/api/report')
def api_report():

    date_from = request.args.get('from')
    date_to = request.args.get('to')

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT %s::date - %s::date",(date_to,date_from))
    days = cur.fetchone()[0]

    if days <= 31:
        group = "DATE(operation_date)"
        label_format = "YYYY-MM-DD"
    elif days <= 180:
        group = "DATE_TRUNC('week', operation_date)"
        label_format = "YYYY-MM-DD"
    else:
        group = "DATE_TRUNC('month', operation_date)"
        label_format = "YYYY-MM"

    cur.execute(f"""
        SELECT COALESCE(SUM(quantity),0)
        FROM stock_operations
        WHERE operation_type='OUT'
        AND sell_type='normal'
        AND operation_date BETWEEN %s AND %s
    """,(date_from,date_to))
    sold_normal = cur.fetchone()[0]

    cur.execute(f"""
        SELECT COALESCE(SUM(quantity),0)
        FROM stock_operations
        WHERE operation_type='OUT'
        AND sell_type='defect'
        AND operation_date BETWEEN %s AND %s
    """,(date_from,date_to))
    sold_defect = cur.fetchone()[0]

    cur.execute("""
        SELECT COUNT(*)
        FROM eurocube_stage_history
        WHERE to_stage_id = 7
        AND moved_at BETWEEN %s AND %s
    """,(date_from,date_to))
    defect_created = cur.fetchone()[0]

    cur.execute(f"""
        SELECT
        TO_CHAR(DATE_TRUNC('day', created_at), '{label_format}'),
        SUM(CASE WHEN type='income' THEN amount ELSE 0 END),
        SUM(CASE WHEN type='expense' THEN amount ELSE 0 END)
        FROM finance_transactions
        WHERE created_at BETWEEN %s AND %s
        GROUP BY 1
        ORDER BY 1
    """,(date_from,date_to))
    fin = cur.fetchall()

    fin_labels=[r[0] for r in fin]
    fin_inc=[float(r[1]) for r in fin]
    fin_exp=[float(r[2]) for r in fin]

    profit_total = sum(fin_inc) - sum(fin_exp)

    cur.execute(f"""
        SELECT
        TO_CHAR({group}, '{label_format}'),
        SUM(quantity)
        FROM stock_operations
        WHERE operation_type='OUT'
        AND operation_date BETWEEN %s AND %s
        GROUP BY 1
        ORDER BY 1
    """,(date_from,date_to))
    sales = cur.fetchall()

    sales_labels=[r[0] for r in sales]
    sales_values=[float(r[1]) for r in sales]

    # ===== ТЕМП РОСТА ПРОДАЖ =====

    growth = 0

    if len(sales_values) >= 2 and sales_values[-2] != 0:
        growth = ((sales_values[-1] - sales_values[-2]) / sales_values[-2]) * 100

    # ===== тренд (простая линия)
    trend=[]
    for i in range(len(sales_values)):
        trend.append(sum(sales_values[:i+1])/(i+1))

    # ===== состояние кубов
    cur.execute("""
        SELECT
        COUNT(*) FILTER (WHERE stage_id=1),
        COUNT(*) FILTER (WHERE stage_id=2),
        COUNT(*) FILTER (WHERE stage_id=3),
        COUNT(*) FILTER (WHERE stage_id=4),
        COUNT(*) FILTER (WHERE stage_id=5),
        COUNT(*) FILTER (WHERE stage_id=7)
        FROM eurocubes
        WHERE stage_id != 6
    """)
    stages=list(cur.fetchone())

    cur.close()
    conn.close()

    return jsonify({
        "kpi":{
            "sold_normal":int(sold_normal),
            "sold_defect":int(sold_defect),
            "defect_created":int(defect_created),
            "profit":round(profit_total,2),
            "growth": round(growth,1)
        },
        "sales":{
            "labels":sales_labels,
            "values":sales_values,
            "trend":trend
        },
        "finance":{
            "labels":fin_labels,
            "income":fin_inc,
            "expense":fin_exp
        },
        "stages":stages
    })

@app.route('/settings')
@role_required(['administrator','director'])
def settings():
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("SELECT id, name FROM products ORDER BY id")
    products = cur.fetchall()

    cur.close()
    conn.close()

    return render_template(
        'settings.html',
        products=products
    )
@app.route('/create_user', methods=['POST'])
@role_required(['administrator','director'])
def create_user():

    full_name = request.form['full_name']
    login = request.form['login']
    password = request.form['password']
    role = request.form['role']

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        INSERT INTO users(login,password_hash,role,full_name,must_change_password)
        VALUES(%s,%s,%s,%s,TRUE)
    """,(
        login,
        generate_password_hash(password),
        role,
        full_name
    ))

    conn.commit()
    cur.close()
    conn.close()

    return jsonify({"status":"ok"})

@app.route('/delete_user/<int:id>', methods=['POST'])
def delete_user(id):

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        UPDATE users
        SET is_active = FALSE
        WHERE id=%s
    """,(id,))

    conn.commit()
    cur.close()
    conn.close()

    return jsonify({"status":"ok"})


@app.route('/api/users')
def api_users():

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("""
        SELECT id, full_name, login, role, is_active
        FROM users
        ORDER BY id DESC
    """)

    data = cur.fetchall()

    cur.close()
    conn.close()

    return jsonify(data)

@app.route('/add_product', methods=['POST'])
def add_product():
    name = request.form['name']

    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("INSERT INTO products (name) VALUES (%s)", (name,))
    conn.commit()

    cur.close()
    conn.close()

    return redirect(url_for('settings'))

@app.route('/delete_product/<int:id>', methods=['POST'])
def delete_product(id):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute("DELETE FROM products WHERE id=%s", (id,))
    conn.commit()

    cur.close()
    conn.close()
    return redirect(url_for('settings'))

@app.route('/logout')
def logout():
    session.clear()
    return redirect('/')

if __name__== '__main__':
    app.run(host='0.0.0.0', port=5000)