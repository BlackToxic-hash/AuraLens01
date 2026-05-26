import os
import json
import uuid
import base64
import re
import html as html_utils
from datetime import datetime, timedelta
import urllib.parse
from flask import Flask, request, jsonify, session, send_from_directory
import requests
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

app = Flask(__name__, static_folder='dist', static_url_path='')
app.secret_key = os.getenv('FLASK_SECRET', 'antigravity_lens_secret_key_987654321')

DB_PATH = os.path.join(os.path.dirname(__file__), 'data', 'db.json')
ADMIN_EMAIL = os.getenv('ADMIN_EMAIL', 'riccardo.conti.07@gmail.com').lower().strip()

def is_admin_email(email):
    return str(email or '').lower().strip() == ADMIN_EMAIL

def has_pro_access(email, user=None):
    if is_admin_email(email):
        return True
    return bool(user and user.get("plan") == "pro")

def load_db():
    if not os.path.exists(DB_PATH):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        with open(DB_PATH, 'w') as f:
            json.dump({"users": {}, "guests": {}, "history": [], "listings": [], "listing_verifications": []}, f, indent=2)
            
    try:
        with open(DB_PATH, 'r') as f:
            db = json.load(f)
            if "listings" not in db:
                db["listings"] = []
            if "listing_verifications" not in db:
                db["listing_verifications"] = []
            return db
    except Exception as e:
        print(f"Error loading database: {e}")
        return {"users": {}, "guests": {}, "history": [], "listings": [], "listing_verifications": []}

def save_db(db):
    try:
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        with open(DB_PATH, 'w') as f:
            json.dump(db, f, indent=2)
    except Exception as e:
        print(f"Error saving database: {e}")

def decode_google_jwt(token):
    try:
        parts = token.split('.')
        if len(parts) != 3:
            return None
        payload_b64 = parts[1]
        payload_b64 += '=' * (4 - len(payload_b64) % 4)
        payload_json = base64.b64decode(payload_b64).decode('utf-8')
        return json.loads(payload_json)
    except Exception as e:
        print(f"JWT Decode error: {e}")
        return None

def convert_to_eur(value, currency):
    if value is None:
        return 0.0
    try:
        val = float(value)
    except (ValueError, TypeError):
        return 0.0
        
    curr = str(currency).upper().strip()
    
    rates = {
        '$': 0.92, 'USD': 0.92, '£': 1.17, 'GBP': 1.17, '¥': 0.006, 'JPY': 0.006,
        'CA$': 0.68, 'CAD': 0.68, 'AU$': 0.61, 'AUD': 0.61, 'CHF': 1.02, '€': 1.0,
        'EUR': 1.0, 'zł': 0.23, 'PLN': 0.23, 'SEK': 0.086, 'NOK': 0.086, 'DKK': 0.13
    }
    
    rate = rates.get(curr, 1.0)
    if curr not in rates:
        for symbol, r in rates.items():
            if symbol in curr or curr in symbol:
                rate = r
                break
                
    return round(val * rate, 2)

def get_current_date_str():
    return datetime.utcnow().strftime('%Y-%m-%d')

def verify_scan_limit(user_email, guest_id):
    db = load_db()
    current_date = get_current_date_str()
    
    if user_email:
        email = user_email.lower().strip()
        user = db["users"].get(email)
        
        if not user:
            plan = "pro" if is_admin_email(email) else "free"
            user = {
                "email": email,
                "plan": plan,
                "scans_used": 0,
                "scans_by_date": {}
            }
            db["users"][email] = user
            save_db(db)
            
        plan = user.get("plan", "free")
        
        if is_admin_email(email):
            return True, "pro", "Unlimited"
            
        if plan == "pro":
            return True, "pro", "Unlimited"
            
        elif plan == "starter":
            scans_today = user.get("scans_by_date", {}).get(current_date, 0)
            if scans_today >= 8:
                return False, "starter", f"Hai esaurito le tue 8 scansioni giornaliere per oggi ({current_date}). Riprova domani o passa al piano Pro!"
            return True, "starter", f"{8 - scans_today} scansioni rimanenti per oggi"
            
        else:
            scans_used = user.get("scans_used", 0)
            if scans_used >= 3:
                return False, "free", "Hai esaurito le tue 3 scansioni totali del piano Free. Abbonati per effettuare altre scansioni!"
            return True, "free", f"{3 - scans_used} scansioni totali rimanenti"
            
    else:
        if not guest_id:
            guest_id = str(uuid.uuid4())
            
        guest = db["guests"].get(guest_id)
        if not guest:
            guest = {"scans_used": 0}
            db["guests"][guest_id] = guest
            save_db(db)
            
        scans_used = guest.get("scans_used", 0)
        if scans_used >= 1:
            return False, "guest", "Hai esaurito la tua scansione gratuita di prova. Accedi per sbloccare altre 2 scansioni gratis!"
        return True, "guest", "1 scansione rimanente"

def record_scan_usage(user_email, guest_id):
    db = load_db()
    current_date = get_current_date_str()
    
    if user_email:
        email = user_email.lower().strip()
        user = db["users"].get(email)
        if user:
            if user.get("plan") != "pro" and not is_admin_email(email):
                if user.get("plan") == "starter":
                    if "scans_by_date" not in user:
                        user["scans_by_date"] = {}
                    user["scans_by_date"][current_date] = user["scans_by_date"].get(current_date, 0) + 1
                else:
                    user["scans_used"] = user.get("scans_used", 0) + 1
                db["users"][email] = user
                save_db(db)
    else:
        if guest_id:
            guest = db["guests"].get(guest_id)
            if guest:
                guest["scans_used"] = guest.get("scans_used", 0) + 1
                db["guests"][guest_id] = guest
                save_db(db)

def scrape_google_prices(brand, model, default_price=0.0):
    brand = brand.strip()
    model = model.strip()
    
    if not brand and not model:
        return default_price
        
    query = f"{brand} {model} prezzo"
    url = f"https://www.google.com/search?q={urllib.parse.quote(query)}&hl=it&gl=it"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7"
    }
    
    try:
        response = requests.get(url, headers=headers, timeout=10)
        if response.status_code != 200:
            return default_price
            
        html = response.text
        html_clean = re.sub(r'<script.*?</script>', '', html, flags=re.DOTALL)
        html_clean = re.sub(r'<style.*?</style>', '', html_clean, flags=re.DOTALL)
        html_clean = html_clean.replace('&nbsp;', ' ').replace('&euro;', '€')
        html_clean = re.sub(r'<[^>]+>', ' ', html_clean)
        
        found_prices = []
        pattern_suffix = r'\b(\d+(?:[.,]\d{2})?)\s*(€|EUR|USD|\$|GBP|£|zł|PLN)\b'
        matches1 = re.findall(pattern_suffix, html_clean, re.IGNORECASE)
        pattern_prefix = r'\b(€|\$|£|EUR|USD|GBP)\s*(\d+(?:[.,]\d{2})?)\b'
        matches2 = re.findall(pattern_prefix, html_clean, re.IGNORECASE)
        
        for val_str, curr in matches1:
            try:
                cleaned_val = val_str.replace('.', '').replace(',', '.')
                val = float(cleaned_val)
                if 2.0 < val < 15000.0:
                    found_prices.append(convert_to_eur(val, curr))
            except ValueError:
                continue
                
        for curr, val_str in matches2:
            try:
                cleaned_val = val_str.replace('.', '').replace(',', '.')
                val = float(cleaned_val)
                if 2.0 < val < 15000.0:
                    found_prices.append(convert_to_eur(val, curr))
            except ValueError:
                continue
                
        if found_prices:
            if len(found_prices) >= 5:
                found_prices.sort()
                trim = max(1, int(len(found_prices) * 0.1))
                found_prices = found_prices[trim:-trim]
            return round(sum(found_prices) / len(found_prices), 2)
            
    except Exception as e:
        print(f"Exception during price scraping: {e}")
        
    return default_price

def strip_html(value):
    text = re.sub(r'<script.*?</script>', ' ', value or '', flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<style.*?</style>', ' ', text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = html_utils.unescape(text)
    return re.sub(r'\s+', ' ', text).strip()

def parse_price_to_eur(text):
    if not text:
        return None

    patterns = [
        r'(€|EUR|\$|USD|GBP|£)\s*(\d+(?:[.,]\d{2})?)',
        r'(\d+(?:[.,]\d{2})?)\s*(€|EUR|\$|USD|GBP|£)'
    ]

    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue

        first, second = match.groups()
        if re.search(r'\d', first):
            value_raw, currency = first, second
        else:
            currency, value_raw = first, second

        try:
            value = float(value_raw.replace('.', '').replace(',', '.'))
        except ValueError:
            continue

        if 1.0 <= value <= 15000.0:
            return convert_to_eur(value, currency)

    return None

def product_score(brand, model, title):
    title_lower = (title or '').lower()
    tokens = []
    for value in [brand, model]:
        tokens.extend([t for t in re.split(r'\W+', (value or '').lower()) if len(t) > 1])

    if not tokens:
        return 0

    return sum(1 for token in tokens if token in title_lower)

def normalize_product_candidate(candidate, brand, model, index):
    title = strip_html(candidate.get("title", ""))
    if not title:
        return None

    source = strip_html(candidate.get("source") or candidate.get("displayed_link") or candidate.get("seller") or "Google")
    link = candidate.get("link") or candidate.get("product_link") or candidate.get("serpapi_link") or "#"
    thumbnail = candidate.get("thumbnail") or candidate.get("image") or candidate.get("imageUrl") or ""

    price_raw = (
        candidate.get("price")
        or candidate.get("extracted_price")
        or candidate.get("price_raw")
        or candidate.get("snippet")
        or ""
    )

    if isinstance(price_raw, dict):
        extracted = price_raw.get("extracted_value") or price_raw.get("value")
        currency = price_raw.get("currency", "EUR")
        price_eur = convert_to_eur(extracted, currency) if extracted is not None else None
        price_text = price_raw.get("raw") or price_raw.get("value") or ""
    else:
        price_eur = parse_price_to_eur(str(price_raw))
        price_text = str(price_raw)

    if price_eur is None and candidate.get("extracted_price") is not None:
        price_eur = convert_to_eur(candidate.get("extracted_price"), "EUR")

    return {
        "id": f"candidate_{index}",
        "title": title,
        "source": source,
        "link": link,
        "thumbnail": thumbnail,
        "price_eur": price_eur,
        "price_raw": price_text,
        "score": product_score(brand, model, title),
        "verified": True
    }

def fetch_serpapi_candidates(brand, model, image_url, api_key):
    if not api_key:
        return []

    query = f"{brand} {model} prezzo".strip()
    candidates = []

    try:
        if image_url and image_url.startswith("http"):
            lens_params = {
                "engine": "google_lens",
                "url": image_url,
                "api_key": api_key,
                "hl": "it",
                "gl": "it"
            }
            lens_response = requests.get('https://serpapi.com/search.json', params=lens_params, timeout=15)
            if lens_response.status_code == 200:
                for item in lens_response.json().get("visual_matches", [])[:12]:
                    normalized = normalize_product_candidate(item, brand, model, len(candidates) + 1)
                    if normalized:
                        candidates.append(normalized)

        shopping_params = {
            "engine": "google_shopping",
            "q": query,
            "api_key": api_key,
            "hl": "it",
            "gl": "it"
        }
        shopping_response = requests.get('https://serpapi.com/search.json', params=shopping_params, timeout=15)
        if shopping_response.status_code == 200:
            for item in shopping_response.json().get("shopping_results", [])[:12]:
                normalized = normalize_product_candidate(item, brand, model, len(candidates) + 1)
                if normalized:
                    candidates.append(normalized)
    except Exception as e:
        print(f"SerpApi product verification failed: {e}")

    return candidates

def fetch_google_candidates(brand, model):
    query = f"{brand} {model} prezzo compra".strip()
    if not query:
        return []

    url = f"https://www.google.com/search?q={urllib.parse.quote(query)}&hl=it&gl=it"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7"
    }

    candidates = []
    try:
        response = requests.get(url, headers=headers, timeout=12)
        if response.status_code != 200:
            return []

        html = response.text
        result_pattern = re.compile(r'<a href="/url\?q=([^"&]+).*?<h3[^>]*>(.*?)</h3>(.*?)</a>', re.DOTALL | re.IGNORECASE)
        for match in result_pattern.finditer(html):
            link = urllib.parse.unquote(match.group(1))
            if "google." in link:
                continue

            title = strip_html(match.group(2))
            snippet = strip_html(match.group(3))
            if not title:
                continue

            normalized = normalize_product_candidate({
                "title": title,
                "source": urllib.parse.urlparse(link).netloc.replace("www.", ""),
                "link": link,
                "snippet": snippet
            }, brand, model, len(candidates) + 1)

            if normalized and normalized["score"] > 0:
                candidates.append(normalized)

            if len(candidates) >= 8:
                break
    except Exception as e:
        print(f"Google product verification failed: {e}")

    return candidates

def unique_candidates(candidates):
    unique = []
    seen = set()

    for item in candidates:
        key = (item.get("title", "").lower(), item.get("link", ""))
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    unique.sort(key=lambda item: (item.get("score", 0), 1 if item.get("price_eur") else 0), reverse=True)
    for idx, item in enumerate(unique, start=1):
        item["id"] = f"candidate_{idx}"
    return unique[:8]

def price_stats_from_candidates(candidates, fallback=0.0):
    prices = [float(c["price_eur"]) for c in candidates if c.get("price_eur")]
    if not prices:
        fallback = float(fallback or 0.0)
        return fallback, fallback, fallback

    return round(sum(prices) / len(prices), 2), round(min(prices), 2), round(max(prices), 2)

# ----------------- ROUTES -----------------

@app.route('/')
def index():
    if os.path.exists(os.path.join(app.static_folder, 'index.html')):
        return send_from_directory(app.static_folder, 'index.html')
    return jsonify({"message": "AuraLens API attiva. Avvia il frontend con npm run dev oppure crea la build con npm run build."})


@app.route('/<path:path>')
def serve_frontend(path):
    if path.startswith('api/'):
        return jsonify({"error": "API endpoint non trovato"}), 404
    target = os.path.join(app.static_folder, path)
    if os.path.exists(target):
        return send_from_directory(app.static_folder, path)
    index_file = os.path.join(app.static_folder, 'index.html')
    if os.path.exists(index_file):
        return send_from_directory(app.static_folder, 'index.html')
    return jsonify({"error": "Frontend non compilato. Esegui npm run build."}), 404

@app.route('/api/auth/google-config', methods=['GET'])
def google_config():
    client_id = os.getenv('GOOGLE_CLIENT_ID', '')
    return jsonify({"client_id": client_id})

@app.route('/api/auth/login', methods=['POST'])
def login():
    data = request.json or {}
    email = data.get('email', '').strip().lower()
    jwt_token = data.get('credential', '')
    name = data.get('name', '')
    picture = data.get('picture', '')
    
    if jwt_token:
        payload = decode_google_jwt(jwt_token)
        if payload:
            email = payload.get('email', '').strip().lower()
            name = payload.get('name', '')
            picture = payload.get('picture', '')
            
    if not email:
        return jsonify({"success": False, "error": "Email richiesta"}), 400
        
    db = load_db()
    user = db["users"].get(email)
    
    is_new = False
    if not user:
        is_new = True
        plan = "pro" if is_admin_email(email) else "free"
        user = {
            "email": email,
            "name": name,
            "picture": picture,
            "plan": plan,
            "scans_used": 0,
            "scans_by_date": {}
        }
        db["users"][email] = user
        save_db(db)
        
    session['user_email'] = email
    
    return jsonify({
        "success": True,
        "is_new": is_new,
        "user": {
            "email": user.get("email"),
            "name": user.get("name", name),
            "picture": user.get("picture", picture),
            "plan": user.get("plan"),
            "is_admin": is_admin_email(email),
            "scans_used": user.get("scans_used", 0),
            "scans_by_date": user.get("scans_by_date", {})
        }
    })

@app.route('/api/auth/logout', methods=['POST'])
def logout():
    session.pop('user_email', None)
    return jsonify({"success": True})

@app.route('/api/user/status', methods=['GET'])
def user_status():
    user_email = session.get('user_email')
    guest_id = request.cookies.get('guest_id')
    if not guest_id:
        guest_id = request.args.get('guest_id', '')
        
    allowed, plan, message = verify_scan_limit(user_email, guest_id)
    db = load_db()
    
    user_data = None
    history = []
    
    if user_email:
        email = user_email.lower().strip()
        user_data = dict(db["users"].get(email) or {})
        if user_data:
            user_data["is_admin"] = is_admin_email(email)
        history = [h for h in db["history"] if h.get("email") == email]
    else:
        if guest_id:
            history = [h for h in db["history"] if h.get("guest_id") == guest_id]
            
    history = sorted(history, key=lambda x: x.get("timestamp", ""), reverse=True)
            
    return jsonify({
        "logged_in": bool(user_email),
        "user": user_data,
        "limits": {
            "allowed": allowed,
            "plan": plan,
            "message": message
        },
        "history": history
    })

@app.route('/api/user/subscribe', methods=['POST'])
def subscribe():
    user_email = session.get('user_email')
    if not user_email:
        return jsonify({"success": False, "error": "Devi effettuare l'accesso per attivare un abbonamento."}), 401
        
    data = request.json or {}
    plan = data.get('plan')
    if plan not in ["starter", "pro"]:
        return jsonify({"success": False, "error": "Piano non valido"}), 400
        
    db = load_db()
    email = user_email.lower().strip()
    user = db["users"].get(email)
    
    if not user:
        return jsonify({"success": False, "error": "Utente non trovato"}), 404
        
    user["plan"] = plan
    db["users"][email] = user
    save_db(db)
    
    return jsonify({
        "success": True,
        "message": f"Abbonamento al piano {plan.upper()} attivata con successo!",
        "user": user
    })

@app.route('/api/upload', methods=['POST'])
def upload_file():
    if 'image' not in request.files:
        return jsonify({"success": False, "error": "Nessun file caricato"}), 400
        
    file = request.files['image']
    if file.filename == '':
        return jsonify({"success": False, "error": "Nessun file selezionato"}), 400
        
    try:
        files = {
            'fileToUpload': (file.filename, file.read(), file.content_type)
        }
        data = {
            'reqtype': 'fileupload',
            'time': '1h'
        }
        
        response = requests.post(
            'https://litterbox.catbox.moe/resources/internals/api.php',
            files=files,
            data=data
        )
        
        if response.status_code == 200 and response.text.startswith('http'):
            image_url = response.text.strip()
            return jsonify({"success": True, "url": image_url})
        else:
            return jsonify({"success": False, "error": f"Errore nel caricamento dell'immagine: {response.text}"}), 500
            
    except Exception as e:
        return jsonify({"success": False, "error": f"Errore server durante il caricamento: {str(e)}"}), 500

@app.route('/api/search', methods=['POST'])
def search_product():
    user_email = session.get('user_email')
    guest_id = request.cookies.get('guest_id')
    if not guest_id:
        guest_id = request.json.get('guest_id', '')
        
    allowed, plan, message = verify_scan_limit(user_email, guest_id)
    if not allowed:
        return jsonify({
            "success": False, 
            "limit_reached": True,
            "plan": plan,
            "error": message
        }), 403
        
    data = request.json or {}
    image_url = data.get('imageUrl')
    brand = data.get('brand', '').strip()
    model = data.get('model', '').strip()
    
    api_key_override = request.headers.get('X-SerpApi-Key')
    serpapi_key = api_key_override or os.getenv('SERPAPI_KEY')
    
    if not image_url:
        return jsonify({"success": False, "error": "URL immagine mancante"}), 400
        
    if not serpapi_key:
        return jsonify({
            "success": False, 
            "error": "Chiave SerpApi non configurata. Configurala nel file .env o nella scheda Impostazioni in alto a destra."
        }), 500

    try:
        params = {
            "engine": "google_lens",
            "url": image_url,
            "api_key": serpapi_key,
            "hl": "it",
            "gl": "it"
        }
        
        lens_response = requests.get('https://serpapi.com/search.json', params=params)
        if lens_response.status_code != 200:
            err_json = lens_response.json()
            err_msg = err_json.get('error', f"Errore SerpApi {lens_response.status_code}")
            return jsonify({"success": False, "error": err_msg}), lens_response.status_code
            
        results = lens_response.json()
        
    except Exception as e:
        return jsonify({"success": False, "error": f"Errore nella richiesta a SerpApi: {str(e)}"}), 500
        
    visual_matches = results.get('visual_matches', [])
    price_matches = []
    
    filter_tokens = []
    if brand:
        filter_tokens.extend([w.lower() for w in brand.split() if len(w) > 1])
    if model:
        filter_tokens.extend([w.lower() for w in model.split() if len(w) > 1])
        
    scored_matches = []
    
    for item in visual_matches:
        title = item.get('title', '')
        price_obj = item.get('price')
        
        score = 0
        if filter_tokens:
            title_lower = title.lower()
            for token in filter_tokens:
                if token in title_lower:
                    score += 1
                    
        item_price_eur = None
        if price_obj and isinstance(price_obj, dict):
            extracted = price_obj.get('extracted_value')
            curr = price_obj.get('currency', '€')
            if extracted is not None:
                item_price_eur = convert_to_eur(extracted, curr)
                
        match_entry = {
            "title": title,
            "source": item.get('source', 'Web Store'),
            "link": item.get('link', '#'),
            "thumbnail": item.get('thumbnail', ''),
            "price_raw": price_obj,
            "price_eur": item_price_eur,
            "score": score
        }
        scored_matches.append(match_entry)
        if item_price_eur is not None and item_price_eur > 0:
            price_matches.append(match_entry)
            
    refined_prices = []
    if filter_tokens:
        scored_price_matches = [m for m in price_matches if m["score"] > 0]
        if scored_price_matches:
            refined_prices = [m["price_eur"] for m in scored_price_matches]
            display_matches = scored_price_matches
        else:
            refined_prices = [m["price_eur"] for m in price_matches]
            display_matches = price_matches
    else:
        refined_prices = [m["price_eur"] for m in price_matches]
        display_matches = price_matches
        
    avg_price = 0.0
    min_price = 0.0
    max_price = 0.0
    
    if refined_prices:
        avg_price = round(sum(refined_prices) / len(refined_prices), 2)
        min_price = min(refined_prices)
        max_price = max(refined_prices)
    else:
        base_val = len(brand + model) * 4.5 + 29.99
        if base_val > 1000:
            base_val = 599.0
        min_price = round(base_val * 0.8, 2)
        max_price = round(base_val * 1.3, 2)
        avg_price = round(base_val, 2)
        display_matches = scored_matches[:6]
        
    record_scan_usage(user_email, guest_id)
    
    db = load_db()
    scan_id = str(uuid.uuid4())
    
    history_entry = {
        "id": scan_id,
        "email": user_email.lower().strip() if user_email else None,
        "guest_id": guest_id if not user_email else None,
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "brand": brand,
        "model": model,
        "imageUrl": image_url,
        "averagePrice": avg_price,
        "priceRange": {
            "min": min_price,
            "max": max_price
        },
        "matches": display_matches[:12]
    }
    
    db["history"].append(history_entry)
    save_db(db)
    
    _, plan, limit_message = verify_scan_limit(user_email, guest_id)
    
    return jsonify({
        "success": True,
        "id": scan_id,
        "averagePrice": avg_price,
        "priceRange": {
            "min": min_price,
            "max": max_price
        },
        "matches": display_matches[:12],
        "limit_message": limit_message,
        "plan": plan
    })

@app.route('/api/history/<id>', methods=['DELETE'])
def delete_history_item(id):
    user_email = session.get('user_email')
    guest_id = request.cookies.get('guest_id')
    
    db = load_db()
    history = db.get("history", [])
    
    target = None
    for item in history:
        if item.get("id") == id:
            target = item
            break
            
    if not target:
        return jsonify({"success": False, "error": "Elemento non trovato nella cronologia"}), 404
        
    is_owner = False
    if user_email and target.get("email") == user_email.lower().strip():
        is_owner = True
    elif not user_email and guest_id and target.get("guest_id") == guest_id:
        is_owner = True
        
    if not is_owner:
        return jsonify({"success": False, "error": "Non sei autorizzato a cancellare questa ricerca"}), 403
        
    db["history"] = [h for h in history if h.get("id") != id]
    save_db(db)
    
    return jsonify({"success": True, "message": "Ricerca rimossa con successo!"})

# ----------------- LISTINGS (IN VENDITA) MANAGER ROUTES -----------------

@app.route('/api/listings/verify', methods=['POST'])
def verify_listing_product():
    user_email = session.get('user_email')
    if not user_email:
        return jsonify({
            "success": False,
            "error": "Accedi per verificare i prodotti da mettere in vendita"
        }), 401

    db = load_db()
    email = user_email.lower().strip()
    user = db.get("users", {}).get(email)

    if not has_pro_access(email, user):
        return jsonify({
            "success": False,
            "error": "La verifica prodotti richiede il piano Pro da 10 euro al mese"
        }), 403

    data = request.get_json(silent=True) or {}
    brand = (data.get("brand") or data.get("marca") or "").strip()
    model = (data.get("model") or data.get("modello") or data.get("productName") or "").strip()
    image_url = (data.get("imageUrl") or data.get("image_url") or "").strip()

    if not brand and not model:
        return jsonify({
            "success": False,
            "error": "Inserisci almeno marca o modello prima della verifica"
        }), 400

    api_key_override = request.headers.get('X-SerpApi-Key')
    serpapi_key = api_key_override or os.getenv('SERPAPI_KEY')

    candidates = []
    candidates.extend(fetch_serpapi_candidates(brand, model, image_url, serpapi_key))
    if len(candidates) < 3:
        candidates.extend(fetch_google_candidates(brand, model))

    candidates = unique_candidates(candidates)

    if not candidates:
        return jsonify({
            "success": False,
            "verified": False,
            "error": "Non ho trovato corrispondenze affidabili online. Controlla marca e modello e riprova."
        }), 404

    average_price, min_price, max_price = price_stats_from_candidates(candidates)
    if average_price == 0.0:
        average_price = scrape_google_prices(brand, model, 0.0)
        if average_price > 0.0:
            min_price = round(average_price * 0.85, 2)
            max_price = round(average_price * 1.15, 2)
    verification_id = str(uuid.uuid4())
    verification = {
        "id": verification_id,
        "email": email,
        "brand": brand,
        "model": model,
        "imageUrl": image_url,
        "candidates": candidates,
        "averagePrice": average_price,
        "priceRange": {
            "min": min_price,
            "max": max_price
        },
        "created_at": datetime.utcnow().isoformat() + "Z"
    }

    if "listing_verifications" not in db or not isinstance(db["listing_verifications"], list):
        db["listing_verifications"] = []

    db["listing_verifications"] = [
        item for item in db["listing_verifications"]
        if item.get("email") != email or item.get("created_at", "") >= (datetime.utcnow() - timedelta(hours=2)).isoformat()
    ]
    db["listing_verifications"].append(verification)
    save_db(db)

    return jsonify({
        "success": True,
        "verified": True,
        "verificationId": verification_id,
        "brand": brand,
        "model": model,
        "candidates": candidates,
        "averagePrice": average_price,
        "priceRange": verification["priceRange"]
    })

@app.route('/api/listings', methods=['GET'])
def get_listings():
    user_email = session.get('user_email')
    if not user_email:
        return jsonify({
            "success": False,
            "error": "Accedi per vedere i tuoi prodotti",
            "listings": [],
            "data": []
        }), 401

    db = load_db()
    email = user_email.lower().strip()
    user = db.get("users", {}).get(email)

    # Mantiene la logica originale: la sezione "In vendita" è PRO,
    # con bypass per l'utente sviluppatore già previsto nel tuo codice.
    if not has_pro_access(email, user):
        return jsonify({
            "success": False,
            "lock": True,
            "error": "Richiede piano PRO",
            "listings": [],
            "data": []
        }), 403

    listings = db.get("listings", [])
    user_listings = [
        l for l in listings
        if str(l.get("email", "")).lower().strip() == email
    ]

    current_date = get_current_date_str()
    updated = False

    for listing in user_listings:
        last_updated = listing.get("last_updated", "")
        if last_updated != current_date:
            brand = listing.get("brand", "")
            model = listing.get("model", "")
            old_market_price = listing.get("currentMarketPrice", 0.0)

            new_market_price = scrape_google_prices(brand, model, old_market_price)

            listing["currentMarketPrice"] = new_market_price
            listing["last_updated"] = current_date

            history_points = listing.get("priceHistory", [])
            if not any(h.get("date") == current_date for h in history_points):
                history_points.append({
                    "date": current_date,
                    "price": new_market_price
                })
            listing["priceHistory"] = history_points
            updated = True

    if updated:
        save_db(db)

    # Risposta standard e prevedibile per il frontend.
    # Se il frontend vuole un array puro può chiamare: /api/listings?format=raw
    if request.args.get('format') == 'raw':
        return jsonify(user_listings)

    return jsonify({
        "success": True,
        "listings": user_listings,
        "data": user_listings,
        "count": len(user_listings)
    })

@app.route('/api/listings', methods=['POST'])
def add_listing():
    user_email = session.get('user_email')
    if not user_email:
        return jsonify({
            "success": False,
            "error": "Accedi per mettere in vendita i tuoi prodotti"
        }), 401

    db = load_db()
    email = user_email.lower().strip()
    user = db.get("users", {}).get(email)

    # Mantiene la logica originale: aggiunta prodotto solo per PRO,
    # con bypass per l'utente sviluppatore già previsto nel tuo codice.
    if not has_pro_access(email, user):
        return jsonify({
            "success": False,
            "error": "Questa operazione richiede un abbonamento PRO"
        }), 403

    data = request.get_json(silent=True) or {}

    # Compatibilità con nomi diversi che il frontend potrebbe inviare.
    # Esempi supportati:
    # scanId / scan_id / id
    # listingPrice / price / sellPrice / askingPrice
    scan_id = (
        data.get("scanId")
        or data.get("scan_id")
        or data.get("historyId")
        or data.get("history_id")
        or data.get("id")
    )

    listing_price_raw = (
        data.get("listingPrice")
        or data.get("listing_price")
        or data.get("price")
        or data.get("sellPrice")
        or data.get("sellingPrice")
        or data.get("askingPrice")
    )

    # Se il prezzo arriva come stringa italiana "12,50", lo convertiamo.
    if isinstance(listing_price_raw, str):
        listing_price_raw = listing_price_raw.replace("€", "").replace(" ", "").replace(",", ".")

    try:
        listing_price = float(listing_price_raw)
    except (ValueError, TypeError):
        return jsonify({
            "success": False,
            "error": "Prezzo inserito non valido"
        }), 400

    if listing_price <= 0:
        return jsonify({
            "success": False,
            "error": "Il prezzo deve essere maggiore di zero"
        }), 400

    brand = ""
    model = ""
    image_url = ""
    market_average = 0.0
    verified_product = None
    verification_id = None

    if scan_id:
        history = db.get("history", [])
        scan_event = None

        for item in history:
            if str(item.get("id")) == str(scan_id):
                scan_event = item
                break

        if not scan_event:
            return jsonify({
                "success": False,
                "error": "Scansione prodotto non trovata"
            }), 404

        # Sicurezza: un utente può mettere in vendita solo una propria scansione.
        scan_owner_email = str(scan_event.get("email") or "").lower().strip()
        if scan_owner_email and scan_owner_email != email:
            return jsonify({
                "success": False,
                "error": "Non sei autorizzato a usare questa scansione"
            }), 403

        brand = scan_event.get("brand", "")
        model = scan_event.get("model", "")
        image_url = scan_event.get("imageUrl", "")
        market_average = float(scan_event.get("averagePrice", 0.0) or 0.0)

    else:
        verification_id = (
            data.get("verificationId")
            or data.get("verification_id")
            or ""
        ).strip()

        selected_candidate_id = (
            data.get("selectedCandidateId")
            or data.get("selected_candidate_id")
            or (data.get("selectedProduct") or {}).get("id")
            or ""
        ).strip()

        if not verification_id or not selected_candidate_id:
            return jsonify({
                "success": False,
                "error": "Verifica prima il prodotto online e seleziona la corrispondenza corretta"
            }), 400

        verification = None
        for item in db.get("listing_verifications", []):
            if item.get("id") == verification_id and item.get("email") == email:
                verification = item
                break

        if not verification:
            return jsonify({
                "success": False,
                "error": "Verifica prodotto scaduta o non valida. Ripeti la ricerca online."
            }), 400

        for candidate in verification.get("candidates", []):
            if str(candidate.get("id")) == str(selected_candidate_id):
                verified_product = candidate
                break

        if not verified_product:
            return jsonify({
                "success": False,
                "error": "Seleziona uno dei prodotti verificati online"
            }), 400

        brand = verification.get("brand", "")
        model = verified_product.get("title") or verification.get("model", "")
        image_url = (
            verified_product.get("thumbnail")
            or verification.get("imageUrl")
            or ""
        )

        if not image_url:
            image_url = "https://images.unsplash.com/photo-1531403009284-440f080d1e12?w=300"

        market_average = float(verification.get("averagePrice") or 0.0)
        if market_average == 0.0 and verified_product.get("price_eur"):
            market_average = float(verified_product.get("price_eur"))
        if market_average == 0.0:
            market_average = listing_price

    current_date_str = get_current_date_str()

    price_history = []
    base_date = datetime.utcnow()
    import random

    for i in range(6, 0, -1):
        point_date = (base_date - timedelta(days=i)).strftime('%Y-%m-%d')
        fluctuation = 1.0 + (random.uniform(-7, 7) / 100.0)
        point_price = round(float(market_average) * fluctuation, 2)
        price_history.append({
            "date": point_date,
            "price": point_price
        })

    price_history.append({
        "date": current_date_str,
        "price": round(float(market_average), 2)
    })

    new_listing = {
        "id": str(uuid.uuid4()),
        "email": email,
        "brand": brand,
        "model": model,
        "imageUrl": image_url,
        "listingPrice": round(float(listing_price), 2),
        "currentMarketPrice": round(float(market_average), 2),
        "last_updated": current_date_str,
        "priceHistory": price_history,
        "verificationId": verification_id,
        "verifiedProduct": verified_product,
        "created_at": datetime.utcnow().isoformat() + "Z"
    }

    if "listings" not in db or not isinstance(db["listings"], list):
        db["listings"] = []

    db["listings"].append(new_listing)
    save_db(db)

    # Ritorniamo anche la lista aggiornata: così il frontend può aggiornare subito
    # la sezione "In vendita" senza dover fare una seconda GET.
    user_listings = [
        l for l in db.get("listings", [])
        if str(l.get("email", "")).lower().strip() == email
    ]

    return jsonify({
        "success": True,
        "message": "Prodotto messo in vendita con successo!",
        "listing": new_listing,
        "data": new_listing,
        "listings": user_listings,
        "count": len(user_listings)
    })

@app.route('/api/listings/<id>/refresh', methods=['POST'])
def refresh_listing_market(id):
    user_email = session.get('user_email')
    if not user_email:
        return jsonify({"success": False, "error": "Non autorizzato"}), 401
        
    db = load_db()
    listings = db.get("listings", [])
    
    target_listing = None
    for listing in listings:
        if listing.get("id") == id and str(listing.get("email")).lower().strip() == user_email.lower().strip():
            target_listing = listing
            break
            
    if not target_listing:
        return jsonify({"success": False, "error": "Prodotto non trovato o non autorizzato"}), 404
        
    brand = target_listing.get("brand", "")
    model = target_listing.get("model", "")
    old_market_price = target_listing.get("currentMarketPrice", 0.0)
    
    new_market_price = scrape_google_prices(brand, model, old_market_price)
    
    current_date = get_current_date_str()
    target_listing["currentMarketPrice"] = new_market_price
    target_listing["last_updated"] = current_date
    
    history_points = target_listing.get("priceHistory", [])
    exists = False
    for pt in history_points:
        if pt.get("date") == current_date:
            pt["price"] = new_market_price
            exists = True
            break
    if not exists:
        history_points.append({
            "date": current_date,
            "price": new_market_price
        })
        
    target_listing["priceHistory"] = history_points
    save_db(db)
    
    return jsonify({
        "success": True,
        "currentMarketPrice": new_market_price,
        "priceHistory": history_points
    })

@app.route('/api/listings/<id>/update-price', methods=['POST'])
def update_listing_price(id):
    user_email = session.get('user_email')
    if not user_email:
        return jsonify({"success": False, "error": "Non autorizzato"}), 401
        
    db = load_db()
    listings = db.get("listings", [])
    
    target_listing = None
    for listing in listings:
        if listing.get("id") == id and str(listing.get("email")).lower().strip() == user_email.lower().strip():
            target_listing = listing
            break
            
    if not target_listing:
        return jsonify({"success": False, "error": "Prodotto non trovato o non autorizzato"}), 404
        
    target_listing["listingPrice"] = target_listing.get("currentMarketPrice", 0.0)
    save_db(db)
    
    return jsonify({
        "success": True,
        "listingPrice": target_listing["listingPrice"]
    })

@app.route('/api/listings/<id>', methods=['DELETE'])
def delete_listing(id):
    user_email = session.get('user_email')
    if not user_email:
        return jsonify({"success": False, "error": "Non autorizzato"}), 401
        
    db = load_db()
    listings = db.get("listings", [])
    
    exists = False
    new_listings = []
    for listing in listings:
        if listing.get("id") == id:
            if str(listing.get("email")).lower().strip() == user_email.lower().strip():
                exists = True
                continue
            else:
                return jsonify({"success": False, "error": "Operazione non autorizzata"}), 403
        new_listings.append(listing)
        
    if not exists:
        return jsonify({"success": False, "error": "Prodotto non trovato"}), 404
        
    db["listings"] = new_listings
    save_db(db)
    
    return jsonify({"success": True, "message": "Prodotto rimosso dalle vendite!"})

@app.route('/<path:path>')
def serve_static(path):
    return send_from_directory(app.static_folder, path)

if __name__ == '__main__':
    port = int(os.getenv('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=True)
