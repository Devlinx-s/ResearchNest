from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
from app import db
from flask_login import UserMixin


class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    first_name = db.Column(db.String(50), nullable=False)
    last_name = db.Column(db.String(50), nullable=True)
    profile_image_url = db.Column(db.String, nullable=True)
    department = db.Column(db.String(100), nullable=True)
    year = db.Column(db.Integer, nullable=True)
    is_admin = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f'<User {self.email}>'


class Department(db.Model):
    __tablename__ = 'departments'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    description = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.now)
    papers = db.relationship('ResearchPaper', backref='dept', lazy=True)


class ResearchPaper(db.Model):
    __tablename__ = 'research_papers'
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    authors = db.Column(db.Text, nullable=False)
    abstract = db.Column(db.Text)
    keywords = db.Column(db.Text)
    filename = db.Column(db.String(255), nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    file_size = db.Column(db.Integer)
    publication_year = db.Column(db.Integer, nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=False)
    status = db.Column(db.String(20), default='pending')
    download_count = db.Column(db.Integer, default=0)
    uploaded_at = db.Column(db.DateTime, default=datetime.now)
    approved_at = db.Column(db.DateTime, nullable=True)
    uploader_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    uploader = db.relationship('User', backref='papers', lazy=True)
    downloads = db.relationship('DownloadLog', backref='paper', lazy=True)


class DownloadLog(db.Model):
    __tablename__ = 'download_logs'
    id = db.Column(db.Integer, primary_key=True)
    paper_id = db.Column(db.Integer, db.ForeignKey('research_papers.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    user = db.relationship('User', backref='downloads', lazy=True)
    ip_address = db.Column(db.String(45))
    user_agent = db.Column(db.String(500))
    downloaded_at = db.Column(db.DateTime, default=datetime.now)


class Keyword(db.Model):
    __tablename__ = 'keywords'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    frequency = db.Column(db.Integer, default=1)
    created_at = db.Column(db.DateTime, default=datetime.now)


class Subject(db.Model):
    __tablename__ = 'subjects'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    code = db.Column(db.String(20), nullable=False)
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)
    units = db.relationship('Unit', backref='subject', lazy=True, cascade='all, delete-orphan')


class Unit(db.Model):
    __tablename__ = 'units'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    order_index = db.Column(db.Integer, default=1)
    created_at = db.Column(db.DateTime, default=datetime.now)
    topics = db.relationship('Topic', backref='unit', lazy=True, cascade='all, delete-orphan')


class Topic(db.Model):
    __tablename__ = 'topics'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text)
    unit_id = db.Column(db.Integer, db.ForeignKey('units.id'), nullable=False)
    difficulty_level = db.Column(db.String(20), default='medium')
    created_at = db.Column(db.DateTime, default=datetime.now)


class QuestionDocument(db.Model):
    __tablename__ = 'question_documents'

    STATUS_PENDING = 'pending'
    STATUS_PROCESSING = 'processing'
    STATUS_EXTRACTING = 'extracting'
    STATUS_SAVING = 'saving'
    STATUS_COMPLETED = 'completed'
    STATUS_FAILED = 'failed'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    file_size = db.Column(db.Integer)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    subject = db.relationship('Subject', backref='question_documents', lazy=True)
    document_type = db.Column(db.String(50), default='question_paper')
    academic_year = db.Column(db.String(20))
    semester = db.Column(db.String(20))
    # Approval status (pending/approved/rejected) — separate from extraction
    status = db.Column(db.String(20), default='approved')  # default approved so questions are usable
    extraction_status = db.Column(db.String(20), default=STATUS_PENDING)
    extraction_progress = db.Column(db.Integer, default=0)
    extraction_message = db.Column(db.String(255), nullable=True)
    total_questions = db.Column(db.Integer, default=0)
    total_pages = db.Column(db.Integer, default=0)
    processed_pages = db.Column(db.Integer, default=0)
    uploaded_at = db.Column(db.DateTime, default=datetime.now)
    extraction_started_at = db.Column(db.DateTime, nullable=True)
    processed_at = db.Column(db.DateTime, nullable=True)
    uploader_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    uploader = db.relationship('User', backref='question_documents', lazy=True)

    questions = db.relationship('Question', backref='document', lazy=True,
                                 cascade='all, delete-orphan')

    def update_status(self, status, message=None, progress=None):
        self.extraction_status = status
        if message:
            self.extraction_message = message
        if progress is not None:
            self.extraction_progress = progress
        if status == self.STATUS_PROCESSING and not self.extraction_started_at:
            self.extraction_started_at = datetime.now()
        elif status in (self.STATUS_COMPLETED, self.STATUS_FAILED):
            self.processed_at = datetime.now()
        from app import db as _db
        _db.session.commit()

    def get_status_info(self):
        return {
            'status': self.extraction_status,
            'progress': self.extraction_progress,
            'message': self.extraction_message or self.extraction_status.capitalize(),
            'total_questions': self.total_questions,
            'total_pages': self.total_pages,
            'processed_pages': self.processed_pages,
            'is_complete': self.extraction_status == self.STATUS_COMPLETED,
            'is_failed': self.extraction_status == self.STATUS_FAILED,
            'started_at': self.extraction_started_at.isoformat() if self.extraction_started_at else None,
            'processed_at': self.processed_at.isoformat() if self.processed_at else None,
        }

    def __repr__(self):
        return f'<QuestionDocument {self.title} ({self.extraction_status})>'


class Question(db.Model):
    __tablename__ = 'questions'
    id = db.Column(db.Integer, primary_key=True)
    question_text = db.Column(db.Text, nullable=False)
    question_type = db.Column(db.String(50), default='text')
    difficulty_level = db.Column(db.String(20), default='medium')
    marks = db.Column(db.Integer, default=1)

    has_image = db.Column(db.Boolean, default=False)
    has_formula = db.Column(db.Boolean, default=False)
    has_table = db.Column(db.Boolean, default=False)
    image_paths = db.Column(db.Text)  # JSON array
    figure_text = db.Column(db.Text)  # words inside its figures/tables (search & categorising only)

    # Categorisation (nullable — filled by auto-categoriser or manually)
    unit_id = db.Column(db.Integer, db.ForeignKey('units.id'), nullable=True)
    topic_id = db.Column(db.Integer, db.ForeignKey('topics.id'), nullable=True)
    unit = db.relationship('Unit', backref='questions', lazy=True)
    topic = db.relationship('Topic', backref='questions', lazy=True)

    # Source document — nullable so manually-added questions work
    document_id = db.Column(db.Integer, db.ForeignKey('question_documents.id'), nullable=True)

    page_number = db.Column(db.Integer)
    question_number = db.Column(db.String(10))
    section = db.Column(db.String(255), nullable=True)

    topic_confidence = db.Column(db.Float, default=0.0)
    unit_confidence = db.Column(db.Float, default=0.0)

    created_at = db.Column(db.DateTime, default=datetime.now)


class GeneratedQuestionPaper(db.Model):
    __tablename__ = 'generated_question_papers'
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    unit_ids = db.Column(db.Text)
    topic_ids = db.Column(db.Text)
    total_marks = db.Column(db.Integer, default=100)
    duration_minutes = db.Column(db.Integer, default=180)
    filename = db.Column(db.String(255), nullable=False)
    file_path = db.Column(db.String(500), nullable=False)
    generated_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    generated_at = db.Column(db.DateTime, default=datetime.now)
    download_count = db.Column(db.Integer, default=0)

    generator = db.relationship('User', backref='generated_papers', lazy=True)
    subject = db.relationship('Subject', backref='generated_papers', lazy=True)
