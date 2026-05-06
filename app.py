import os
import random
from datetime import datetime, timedelta
from flask import Flask, render_template, request, redirect, url_for, flash, send_from_directory, abort
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from models import db, User, Document, Bookmark, FlashcardDeck, Flashcard, RecentView, PdfHighlight
import json
import PyPDF2

from dotenv import load_dotenv

load_dotenv() # Load variables from .env if it exists

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'vui_academia_super_secret_key_2026')

# Handle database URL for production (PostgreSQL) vs development (SQLite)
database_url = os.environ.get('DATABASE_URL')
if database_url:
    # Render and Heroku provide urls starting with postgres://
    # but SQLAlchemy requires postgresql://
    if database_url.startswith('postgres://'):
        database_url = database_url.replace('postgres://', 'postgresql://', 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
else:
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///vui_academia.db'

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'uploads')
app.config['AVATAR_FOLDER'] = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'img', 'avatars')
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50 MB max limit

# Ensure upload folders exist
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs(app.config['AVATAR_FOLDER'], exist_ok=True)

db.init_app(app)
login_manager = LoginManager()
login_manager.login_view = 'login'
login_manager.init_app(app)

# Initialize database tables at startup (required for gunicorn/production)
with app.app_context():
    db.create_all()

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# Decorator to check subscription/trial status
def check_access(func):
    def wrapper(*args, **kwargs):
        if current_user.is_admin:
            return func(*args, **kwargs)
        
        # Check trial
        trial_duration = timedelta(days=1)
        if current_user.subscription_status == 'trial':
            if datetime.utcnow() > current_user.trial_start_date + trial_duration:
                current_user.subscription_status = 'expired'
                db.session.commit()
                return redirect(url_for('checkout'))
        elif current_user.subscription_status == 'expired':
            return redirect(url_for('checkout'))
        
        return func(*args, **kwargs)
    wrapper.__name__ = func.__name__
    return wrapper
@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    return render_template('index.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        user = User.query.filter_by(username=username).first()
        
        if user and check_password_hash(user.password_hash, password):
            login_user(user)
            return redirect(url_for('dashboard'))
        flash('Invalid username or password', 'error')
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        department = request.form.get('department')
        
        if User.query.filter_by(username=username).first():
            flash('Username already exists', 'error')
            return redirect(url_for('register'))
        
        hashed_password = generate_password_hash(password, method='scrypt')
        new_user = User(username=username, password_hash=hashed_password, is_admin=False, department=department)
        db.session.add(new_user)
        db.session.commit()
        
        login_user(new_user)
        return redirect(url_for('dashboard'))
    return render_template('register.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('index'))

@app.route('/dashboard')
@login_required
@check_access
def dashboard():
    department = request.args.get('department', 'all')
    level = request.args.get('level', 'all')
    search_query = request.args.get('q', '')

    query = Document.query
    if department != 'all':
        query = query.filter_by(department=department)
    if level != 'all':
        query = query.filter_by(level=int(level))
    if search_query:
        query = query.filter(Document.title.ilike(f'%{search_query}%'))
    
    documents = query.order_by(Document.upload_date.desc()).all()
    bookmarks = [b.document_id for b in current_user.bookmarks]
    
    # Calculate trial remaining
    trial_remaining = None
    if current_user.subscription_status == 'trial':
        expiry = current_user.trial_start_date + timedelta(days=1)
        trial_remaining = expiry - datetime.utcnow()
        if trial_remaining.total_seconds() < 0:
            trial_remaining = None

    return render_template('dashboard.html', documents=documents, bookmarks=bookmarks, trial_remaining=trial_remaining)

@app.route('/account', methods=['GET', 'POST'])
@login_required
def account():
    if request.method == 'POST':
        email = request.form.get('email')
        
        # Check if email is already used
        if email and email != current_user.email:
            existing = User.query.filter_by(email=email).first()
            if existing:
                flash('Email is already registered by another account.', 'error')
                return redirect(url_for('account'))
            current_user.email = email
            
        if 'profile_picture' in request.files:
            file = request.files['profile_picture']
            if file and file.filename != '':
                filename = secure_filename(f"user_{current_user.id}_{file.filename}")
                file_path = os.path.join(app.config['AVATAR_FOLDER'], filename)
                file.save(file_path)
                current_user.profile_picture = filename
                
        db.session.commit()
        flash('Account updated successfully.', 'success')
        return redirect(url_for('account'))
        
    return render_template('account.html')

# --- STUDY HUB ROUTES ---

@app.route('/study')
@login_required
@check_access
def study_hub():
    decks = FlashcardDeck.query.filter_by(user_id=current_user.id).all()
    return render_template('study_hub.html', decks=decks)

@app.route('/flashcards/create', methods=['POST'])
@login_required
@check_access
def create_flashcard_deck():
    title = request.form.get('title')
    fronts = request.form.getlist('front_text[]')
    backs = request.form.getlist('back_text[]')
    
    if not title or not fronts:
        flash("Deck must have a title and at least one card.", 'error')
        return redirect(url_for('study_hub'))
        
    deck = FlashcardDeck(title=title, user_id=current_user.id)
    db.session.add(deck)
    db.session.commit() # to get deck.id
    
    for f, b in zip(fronts, backs):
        if f and b:
            card = Flashcard(deck_id=deck.id, front_text=f, back_text=b)
            db.session.add(card)
            
    db.session.commit()
    flash("Flashcard deck created!", 'success')
    return redirect(url_for('study_hub'))

@app.route('/flashcards/<int:deck_id>')
@login_required
@check_access
def view_flashcards(deck_id):
    deck = FlashcardDeck.query.get_or_404(deck_id)
    if deck.user_id != current_user.id:
        abort(403)
    return render_template('flashcards.html', deck=deck)



@app.route('/generate/<int:doc_id>', methods=['POST'])
@login_required
@check_access
def generate_materials(doc_id):
    doc = Document.query.get_or_404(doc_id)
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], doc.filename)
    
    # 1. Extract a small amount of text from PDF using PyPDF2
    extracted_text = ""
    try:
        with open(file_path, 'rb') as f:
            reader = PyPDF2.PdfReader(f)
            if len(reader.pages) > 0:
                extracted_text = reader.pages[0].extract_text()
    except Exception as e:
        flash(f'Error reading PDF: {str(e)}', 'error')
        return redirect(url_for('dashboard'))
        
    # Dynamic Flashcard Deck Mock Logic
    deck = FlashcardDeck(title=f"AI Flashcards: {doc.title}", user_id=current_user.id, document_id=doc.id)
    db.session.add(deck)
    db.session.flush() # get deck id
    
    words = [w for w in extracted_text.split() if len(w) > 5 and w.isalpha()] if extracted_text else []
    
    if not words:
        flash("Warning: Could not extract text from this PDF (it may be scanned). Used generic fallback concepts.", "warning")
        
    for i in range(5):
        concept = random.choice(words).capitalize() if words else f"Key Concept {i+1}"
        
        card = Flashcard(
            deck_id=deck.id, 
            front_text=concept, 
            back_text=f"This is an auto-generated definition for {concept} extracted from the document text."
        )
        db.session.add(card)
    

    
    flash("Study materials successfully generated using AI Mock Model!", 'success')
    return redirect(url_for('study_hub'))



@app.route('/admin', methods=['GET', 'POST'])
@login_required
def admin():
    if not current_user.is_admin:
        abort(403)
    
    if request.method == 'POST':
        if 'file' not in request.files:
            flash('No file part', 'error')
            return redirect(request.url)
        file = request.files['file']
        if file.filename == '':
            flash('No selected file', 'error')
            return redirect(request.url)
        
        title = request.form.get('title')
        department = request.form.get('department')
        level = request.form.get('level')
        
        if file and file.filename.endswith('.pdf'):
            filename = secure_filename(file.filename)
            # Make unique filename
            timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
            unique_filename = f"{timestamp}_{filename}"
            
            file_path = os.path.join(app.config['UPLOAD_FOLDER'], unique_filename)
            file.save(file_path)
            
            new_doc = Document(title=title, filename=unique_filename, department=department, level=int(level))
            db.session.add(new_doc)
            db.session.commit()
            
            flash('File successfully uploaded', 'success')
            return redirect(url_for('admin'))
    
    documents = Document.query.order_by(Document.upload_date.desc()).all()
    return render_template('admin.html', documents=documents)

@app.route('/admin/delete/<int:doc_id>', methods=['POST'])
@login_required
def delete_document(doc_id):
    if not current_user.is_admin:
        abort(403)
    
    doc = Document.query.get_or_404(doc_id)
    
    # Delete file
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], doc.filename)
    if os.path.exists(file_path):
        os.remove(file_path)
        
    # Delete from DB
    db.session.delete(doc)
    db.session.commit()
    flash('Document deleted successfully', 'success')
    return redirect(url_for('admin'))

@app.route('/view/<int:doc_id>')
@login_required
@check_access
def view_document(doc_id):
    doc = Document.query.get_or_404(doc_id)
    
    # Log recent view
    # Check if already exists today or just update the timestamp
    recent = RecentView.query.filter_by(user_id=current_user.id, document_id=doc.id).first()
    if recent:
        recent.viewed_at = datetime.utcnow()
    else:
        recent = RecentView(user_id=current_user.id, document_id=doc.id)
        db.session.add(recent)
    db.session.commit()
    
    highlights = PdfHighlight.query.filter_by(user_id=current_user.id, document_id=doc.id).all()
    
    return render_template('view.html', document=doc, highlights=highlights)

@app.route('/pdf/<filename>')
@login_required
@check_access
def serve_pdf(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

@app.route('/bookmark/<int:doc_id>', methods=['POST'])
@login_required
@check_access
def toggle_bookmark(doc_id):
    doc = Document.query.get_or_404(doc_id)
    existing_bookmark = Bookmark.query.filter_by(user_id=current_user.id, document_id=doc.id).first()
    
    if existing_bookmark:
        db.session.delete(existing_bookmark)
        db.session.commit()
        return {'status': 'removed'}
    else:
        new_bookmark = Bookmark(user_id=current_user.id, document_id=doc.id)
        db.session.add(new_bookmark)
        db.session.commit()
        return {'status': 'added'}

@app.route('/recent')
@login_required
def recent_history():
    recent_views = RecentView.query.filter_by(user_id=current_user.id).order_by(RecentView.viewed_at.desc()).all()
    return render_template('recent.html', recent_views=recent_views)

@app.route('/bookmarks')
@login_required
def bookmarks_view():
    user_bookmarks = Bookmark.query.filter_by(user_id=current_user.id).order_by(Bookmark.date_bookmarked.desc()).all()
    return render_template('bookmarks.html', bookmarks=user_bookmarks)

@app.route('/api/highlight', methods=['POST'])
@login_required
def save_highlight():
    data = request.json
    doc_id = data.get('doc_id')
    text = data.get('text')
    page_num = data.get('page_num', 1)
    
    if not doc_id or not text:
        return {'error': 'Missing data'}, 400
        
    highlight = PdfHighlight(user_id=current_user.id, document_id=doc_id, text=text, page_num=page_num)
    db.session.add(highlight)
    db.session.commit()
    
    return {'status': 'success', 'id': highlight.id}

@app.route('/api/highlight/<int:h_id>', methods=['DELETE'])
@login_required
def delete_highlight(h_id):
    highlight = PdfHighlight.query.get_or_404(h_id)
    if highlight.user_id != current_user.id:
        abort(403)
    db.session.delete(highlight)
    db.session.commit()
    return {'status': 'deleted'}

@app.route('/checkout', methods=['GET', 'POST'])
@login_required
def checkout():
    if current_user.subscription_status == 'active':
        return redirect(url_for('dashboard'))
        
    if request.method == 'POST':
        # Stub for payment verification
        # In a real app, verify with Paystack/Flutterwave API here
        current_user.subscription_status = 'active'
        db.session.commit()
        flash('Payment successful! Your premium subscription is active.', 'success')
        return redirect(url_for('dashboard'))
        
    return render_template('checkout.html')

if __name__ == '__main__':
    # Use port from environment variable (default to 5000)
    port = int(os.environ.get('PORT', 5000))
    debug_mode = os.environ.get('FLASK_ENV') == 'development'
    app.run(host='0.0.0.0', debug=debug_mode, port=port)
