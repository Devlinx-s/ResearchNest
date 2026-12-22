import os
import logging
from logging.handlers import RotatingFileHandler
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO
from flask_migrate import Migrate
from sqlalchemy.orm import DeclarativeBase
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO)

class Base(DeclarativeBase):
    pass

db = SQLAlchemy(model_class=Base)

# Create the app
app = Flask(__name__)
app.config.from_pyfile('config.py')
os.makedirs(app.instance_path, exist_ok=True)
app.config['SQLALCHEMY_DATABASE_URI'] = (os.environ.get('RESEARCHNEST_DATABASE_URI') or
                                         'sqlite:///' + os.path.join(app.instance_path, 'researchnest.db'))
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = os.environ.get('RESEARCHNEST_UPLOAD_FOLDER') or os.path.join(app.instance_path, 'uploads')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size


def _secret_key():
    """SECRET_KEY from the environment, else a random key kept in instance/.
    Never a hard-coded value: anyone knowing it could forge login sessions."""
    key = os.environ.get('SECRET_KEY')
    if key:
        return key
    path = os.path.join(app.instance_path, 'secret_key')
    if not os.path.exists(path):
        import secrets
        with open(path, 'w') as fh:
            fh.write(secrets.token_hex(32))
        os.chmod(path, 0o600)
    with open(path) as fh:
        return fh.read().strip()


app.config['SECRET_KEY'] = _secret_key()
app.config['DEBUG'] = os.environ.get('FLASK_DEBUG') == '1'

# Sessions: HttpOnly, SameSite, 8-hour lifetime; Secure when served over HTTPS
from datetime import timedelta  # noqa: E402
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('RESEARCHNEST_HTTPS') == '1',
    REMEMBER_COOKIE_HTTPONLY=True,
    REMEMBER_COOKIE_SECURE=os.environ.get('RESEARCHNEST_HTTPS') == '1',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    WTF_CSRF_TIME_LIMIT=None,          # token valid for the whole session
)

# Configure logging
if not os.path.exists('logs'):
    os.makedirs('logs')

# File handler for logging
file_handler = RotatingFileHandler('logs/app.log', maxBytes=10240, backupCount=10)
file_handler.setFormatter(logging.Formatter(
    '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'))
file_handler.setLevel(logging.INFO)

# Console handler for development
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.DEBUG)
console_handler.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))

# Get the root logger
logger = logging.getLogger()
logger.setLevel(logging.DEBUG)
logger.addHandler(file_handler)
logger.addHandler(console_handler)

# Set Werkzeug logger level
logging.getLogger('werkzeug').setLevel(logging.INFO)

# Initialize extensions
db.init_app(app)
from flask_wtf.csrf import CSRFProtect  # noqa: E402
csrf = CSRFProtect(app)          # every POST/PUT/DELETE needs a valid token
socketio = SocketIO(app, logger=False, engineio_logger=False)
migrate = Migrate(app, db)

# Configure logging for SocketIO
socketio_log = logging.getLogger('socketio')
socketio_log.setLevel(logging.ERROR)
engineio_log = logging.getLogger('engineio')
engineio_log.setLevel(logging.ERROR)

# Create upload directory if it doesn't exist
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

def initialize_database():
    """Initialize database with fresh schema and sample data."""
    from models import Department, User, Subject, Unit, Topic
    
    # Create all tables
    db.create_all()
    logging.info("Database tables created")
    
    # Check if already initialized
    if Department.query.count() > 0:
        logging.info("Database already initialized")
        return
    
    # Initialize default departments
    departments_data = [
        'Computer Science',
        'Mathematics', 
        'Physics',
        'Chemistry',
        'Biology',
        'Engineering',
        'Business Administration',
        'Psychology',
        'Education',
        'Literature'
    ]
    
    departments = {}
    for dept_name in departments_data:
        dept = Department(name=dept_name)
        db.session.add(dept)
        departments[dept_name] = dept
    
    db.session.flush()  # Get department IDs

    if os.environ.get('RESEARCHNEST_SAMPLE_DATA') != '1':
        db.session.commit()
        logging.info("Database initialized — open /setup to create the first admin")
        return

    # Optional demo content (RESEARCHNEST_SAMPLE_DATA=1)
    # Initialize sample subjects for Computer Science
    cs_dept = departments['Computer Science']
    subjects_data = [
        {'name': 'Data Structures and Algorithms', 'code': 'CS201', 'dept': cs_dept},
        {'name': 'Database Management Systems', 'code': 'CS301', 'dept': cs_dept},
        {'name': 'Operating Systems', 'code': 'CS302', 'dept': cs_dept},
        {'name': 'Computer Networks', 'code': 'CS401', 'dept': cs_dept},
    ]
    
    # Initialize sample subjects for Mathematics
    math_dept = departments['Mathematics']
    subjects_data.extend([
        {'name': 'Calculus I', 'code': 'MATH101', 'dept': math_dept},
        {'name': 'Linear Algebra', 'code': 'MATH201', 'dept': math_dept},
        {'name': 'Statistics', 'code': 'MATH301', 'dept': math_dept},
    ])
    
    subjects = {}
    for subj_data in subjects_data:
        subject = Subject(
            name=subj_data['name'],
            code=subj_data['code'],
            department_id=subj_data['dept'].id
        )
        db.session.add(subject)
        subjects[subj_data['code']] = subject
    
    db.session.flush()  # Get subject IDs
    
    # Initialize sample units and topics for CS201 (Data Structures)
    dsa_subject = subjects['CS201']
    units_data = [
        {
            'name': 'Arrays and Linked Lists',
            'description': 'Basic data structures for storing collections of data',
            'topics': [
                {'name': 'Array Operations', 'difficulty': 'easy'},
                {'name': 'Singly Linked Lists', 'difficulty': 'medium'},
                {'name': 'Doubly Linked Lists', 'difficulty': 'medium'},
                {'name': 'Circular Linked Lists', 'difficulty': 'hard'}
            ]
        },
        {
            'name': 'Stacks and Queues',
            'description': 'Linear data structures with specific access patterns',
            'topics': [
                {'name': 'Stack Implementation', 'difficulty': 'easy'},
                {'name': 'Queue Implementation', 'difficulty': 'easy'},
                {'name': 'Priority Queues', 'difficulty': 'medium'},
                {'name': 'Deque Operations', 'difficulty': 'medium'}
            ]
        },
        {
            'name': 'Trees and Graphs',
            'description': 'Hierarchical and network data structures',
            'topics': [
                {'name': 'Binary Trees', 'difficulty': 'medium'},
                {'name': 'Binary Search Trees', 'difficulty': 'medium'},
                {'name': 'Graph Traversal', 'difficulty': 'hard'},
                {'name': 'Shortest Path Algorithms', 'difficulty': 'hard'}
            ]
        }
    ]
    
    for idx, unit_data in enumerate(units_data):
        unit = Unit(
            name=unit_data['name'],
            description=unit_data['description'],
            subject_id=dsa_subject.id,
            order_index=idx + 1
        )
        db.session.add(unit)
        db.session.flush()  # Get unit ID
        
        for topic_data in unit_data['topics']:
            topic = Topic(
                name=topic_data['name'],
                unit_id=unit.id,
                difficulty_level=topic_data['difficulty']
            )
            db.session.add(topic)
    
    # Initialize sample units for DBMS (CS301)
    dbms_subject = subjects['CS301']
    dbms_units = [
        {
            'name': 'Relational Model',
            'description': 'Foundation of relational databases',
            'topics': [
                {'name': 'Tables and Relations', 'difficulty': 'easy'},
                {'name': 'Primary and Foreign Keys', 'difficulty': 'medium'},
                {'name': 'Normalization', 'difficulty': 'hard'}
            ]
        },
        {
            'name': 'SQL Queries',
            'description': 'Structured Query Language for database operations',
            'topics': [
                {'name': 'SELECT Statements', 'difficulty': 'easy'},
                {'name': 'JOIN Operations', 'difficulty': 'medium'},
                {'name': 'Subqueries', 'difficulty': 'hard'}
            ]
        }
    ]
    
    for idx, unit_data in enumerate(dbms_units):
        unit = Unit(
            name=unit_data['name'],
            description=unit_data['description'],
            subject_id=dbms_subject.id,
            order_index=idx + 1
        )
        db.session.add(unit)
        db.session.flush()
        
        for topic_data in unit_data['topics']:
            topic = Topic(
                name=topic_data['name'],
                unit_id=unit.id,
                difficulty_level=topic_data['difficulty']
            )
            db.session.add(topic)
    
    # No default admin account: the first admin is created on the /setup page.
    try:
        db.session.commit()
        logging.info("Database initialized successfully — open /setup to create the first admin")
    except Exception as e:
        db.session.rollback()
        logging.error(f"Database initialization failed: {e}")

def _secure_default_accounts():
    """Accounts still using the old published demo password must change it.
    Also make sure a current academic year exists (upgraded databases have none)."""
    from models import User, AcademicYear
    from datetime import datetime as _dt
    try:
        if not AcademicYear.query.first():
            db.session.add(AcademicYear(name=str(_dt.now().year), is_current=True))
        elif not AcademicYear.query.filter_by(is_current=True).first():
            latest = AcademicYear.query.order_by(AcademicYear.name.desc()).first()
            latest.is_current = True
        for user in User.query.filter_by(role=User.ROLE_ADMIN).all():
            if not user.must_change_password and user.check_password('admin123'):
                user.must_change_password = True
                logging.warning(f"{user.email} uses the old demo password — a change is forced at next login")
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        logging.error(f"Default-account check failed: {e}")


# Add custom Jinja2 filters
@app.template_filter('from_json')
def from_json_filter(value):
    """Convert a JSON string to a Python object."""
    import json
    if not value:
        return []
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return []

# Import routes after app initialization
from routes import *  # noqa: E402, F403
from auth import *  # noqa: E402, F403
import school_routes  # noqa: E402,F401

with app.app_context():
    # Patch columns that create_all() can't add to existing SQLite tables —
    # before anything queries the ORM models
    if app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite:///'):
        try:
            from run_migrations import migrate as _repair_schema
            _repair_schema(app.config['SQLALCHEMY_DATABASE_URI'][len('sqlite:///'):], verbose=False)
        except Exception as _e:
            logging.error(f"Schema repair failed: {_e}")
    initialize_database()
    _secure_default_accounts()