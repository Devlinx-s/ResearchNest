from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
from app import db
from flask_login import UserMixin


class User(UserMixin, db.Model):
    __tablename__ = 'users'

    ROLE_ADMIN, ROLE_TEACHER, ROLE_STUDENT = 'admin', 'teacher', 'student'
    ROLES = (ROLE_ADMIN, ROLE_TEACHER, ROLE_STUDENT)
    STATUS_ACTIVE, STATUS_PENDING, STATUS_DISABLED = 'active', 'pending', 'disabled'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    first_name = db.Column(db.String(50), nullable=False)
    last_name = db.Column(db.String(50), nullable=True)
    profile_image_url = db.Column(db.String, nullable=True)
    department = db.Column(db.String(100), nullable=True)
    year = db.Column(db.Integer, nullable=True)
    # legacy flag kept in the table for old scripts; `role` is the source of truth
    legacy_is_admin = db.Column('is_admin', db.Boolean, default=False)
    role = db.Column(db.String(20), nullable=False, default=ROLE_STUDENT)
    status = db.Column(db.String(20), nullable=False, default=STATUS_ACTIVE)
    admission_no = db.Column(db.String(40), nullable=True)
    must_change_password = db.Column(db.Boolean, default=False)
    failed_logins = db.Column(db.Integer, default=0)
    locked_until = db.Column(db.DateTime, nullable=True)
    last_login_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    # ---- role helpers --------------------------------------------------------
    @property
    def is_admin(self):
        return self.role == self.ROLE_ADMIN

    @property
    def is_teacher(self):
        return self.role == self.ROLE_TEACHER

    @property
    def is_student(self):
        return self.role == self.ROLE_STUDENT

    @property
    def is_active(self):
        """Flask-Login refuses to log in / keep logged in anyone not active."""
        return self.status == self.STATUS_ACTIVE

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name or ''}".strip()

    def set_role(self, role):
        if role not in self.ROLES:
            raise ValueError(f"Unknown role {role!r}")
        self.role = role
        self.legacy_is_admin = role == self.ROLE_ADMIN

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def __repr__(self):
        return f'<User {self.email} ({self.role})>'


# ---------------------------------------------------------------------------
# School structure
# ---------------------------------------------------------------------------
class AcademicYear(db.Model):
    __tablename__ = 'academic_years'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(20), unique=True, nullable=False)       # "2026"
    is_current = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.now)


class SchoolClass(db.Model):
    __tablename__ = 'school_classes'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)                    # "Form 2 East"
    level = db.Column(db.String(40))                                   # "Form 2"
    academic_year_id = db.Column(db.Integer, db.ForeignKey('academic_years.id'), nullable=False)
    join_code = db.Column(db.String(16), unique=True, nullable=True)
    join_enabled = db.Column(db.Boolean, default=True)
    join_expires_at = db.Column(db.DateTime, nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.now)

    academic_year = db.relationship('AcademicYear', backref='classes')
    __table_args__ = (db.UniqueConstraint('name', 'academic_year_id', name='uq_class_name_year'),)

    def join_open(self, now=None):
        now = now or datetime.now()
        return bool(self.is_active and self.join_enabled and self.join_code and
                    (self.join_expires_at is None or self.join_expires_at > now))


class Enrollment(db.Model):
    __tablename__ = 'enrollments'
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    class_id = db.Column(db.Integer, db.ForeignKey('school_classes.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)

    student = db.relationship('User', backref=db.backref('enrollments', cascade='all, delete-orphan'))
    school_class = db.relationship('SchoolClass', backref=db.backref('enrollments', cascade='all, delete-orphan'))
    __table_args__ = (db.UniqueConstraint('student_id', 'class_id', name='uq_enrollment'),)


class TeachingAssignment(db.Model):
    """Teacher T teaches subject S to class C."""
    __tablename__ = 'teaching_assignments'
    id = db.Column(db.Integer, primary_key=True)
    teacher_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    class_id = db.Column(db.Integer, db.ForeignKey('school_classes.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subjects.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)

    teacher = db.relationship('User', backref=db.backref('teaching_assignments', cascade='all, delete-orphan'))
    school_class = db.relationship('SchoolClass', backref=db.backref('teaching_assignments', cascade='all, delete-orphan'))
    subject = db.relationship('Subject', backref=db.backref('teaching_assignments', cascade='all, delete-orphan'))
    __table_args__ = (db.UniqueConstraint('teacher_id', 'class_id', 'subject_id', name='uq_teaching'),)


class PaperAssignment(db.Model):
    """A generated paper published to a class; students see it from release_at."""
    __tablename__ = 'paper_assignments'
    id = db.Column(db.Integer, primary_key=True)
    paper_id = db.Column(db.Integer, db.ForeignKey('generated_question_papers.id'), nullable=False)
    class_id = db.Column(db.Integer, db.ForeignKey('school_classes.id'), nullable=False)
    release_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    due_at = db.Column(db.DateTime, nullable=True)
    instructions = db.Column(db.Text)
    published_by = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)

    paper = db.relationship('GeneratedQuestionPaper', backref=db.backref('assignments', cascade='all, delete-orphan'))
    school_class = db.relationship('SchoolClass', backref=db.backref('paper_assignments', cascade='all, delete-orphan'))
    publisher = db.relationship('User')
    __table_args__ = (db.UniqueConstraint('paper_id', 'class_id', name='uq_paper_class'),)


class AuditLog(db.Model):
    __tablename__ = 'audit_logs'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    action = db.Column(db.String(60), nullable=False)
    target_type = db.Column(db.String(40))
    target_id = db.Column(db.Integer)
    detail = db.Column(db.String(500))
    ip = db.Column(db.String(64))
    created_at = db.Column(db.DateTime, default=datetime.now, index=True)

    user = db.relationship('User')


class AppSetting(db.Model):
    __tablename__ = 'app_settings'
    key = db.Column(db.String(60), primary_key=True)
    value = db.Column(db.String(255))

    DEFAULTS = {'practice_daily_limit': '20', 'school_name': 'ResearchNest School'}

    @classmethod
    def get(cls, key):
        row = db.session.get(cls, key)
        return row.value if row else cls.DEFAULTS.get(key)

    @classmethod
    def set(cls, key, value):
        row = db.session.get(cls, key) or cls(key=key)
        row.value = str(value)
        db.session.add(row)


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
    # shown to students taking this subject in the past-papers library
    library_visible = db.Column(db.Boolean, default=False)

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
    # 'exam' = teachers only (default); 'practice' = may appear in students' practice papers
    visibility = db.Column(db.String(20), default='exam', nullable=False)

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
    kind = db.Column(db.String(20), default='exam', nullable=False)   # exam | revision | practice
    question_ids = db.Column(db.Text)                                  # JSON list, for regeneration/audit

    generator = db.relationship('User', backref='generated_papers', lazy=True)
    subject = db.relationship('Subject', backref='generated_papers', lazy=True)
