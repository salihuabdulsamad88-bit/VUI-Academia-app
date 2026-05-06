import os
from app import app, db
from models import User
from werkzeug.security import generate_password_hash

with app.app_context():
    admin_user = User.query.filter_by(username='admin').first()
    if not admin_user:
        hashed_password = generate_password_hash('adminpassword123', method='scrypt')
        new_admin = User(
            username='admin',
            password_hash=hashed_password,
            is_admin=True,
            department='Admin'
        )
        db.session.add(new_admin)
        db.session.commit()
        print("Admin user created successfully.")
    else:
        print("Admin user already exists.")
