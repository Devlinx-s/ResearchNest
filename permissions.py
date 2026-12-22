"""
permissions.py — every access rule in one place.

Routes must use these helpers instead of checking roles themselves:

  * @roles_required('teacher', 'admin')   — who may open a page at all
  * *_query(user)                          — what a user may list
  * can_*(user, obj) / get_or_404(...)     — what a user may touch

Objects outside a user's scope are reported as 404 (not 403) so their
existence isn't revealed. The rules are written down in
docs/school-system-plan.md, section 5.
"""
from datetime import datetime
from functools import wraps

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import or_

from app import db
from models import (AuditLog, Enrollment, GeneratedQuestionPaper, PaperAssignment,
                    Question, QuestionDocument, SchoolClass, Subject, TeachingAssignment,
                    Unit, User)

ADMIN, TEACHER, STUDENT = User.ROLE_ADMIN, User.ROLE_TEACHER, User.ROLE_STUDENT


# ---------------------------------------------------------------------------
# Page-level gate
# ---------------------------------------------------------------------------
def roles_required(*roles):
    """Logged in, active, and one of `roles`. Others get the 403 page."""
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return redirect(url_for('login', next=request.full_path.rstrip('?')))
            if current_user.role not in roles:
                return render_template('403.html'), 403
            return f(*args, **kwargs)
        return wrapper
    return deco


def login_required_active(f):
    """Any logged-in active user (Flask-Login already rejects inactive ones)."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for('login', next=request.full_path.rstrip('?')))
        return f(*args, **kwargs)
    return wrapper


# ---------------------------------------------------------------------------
# Scope: subjects and classes
# ---------------------------------------------------------------------------
def teacher_subject_ids(user):
    return {sid for (sid,) in db.session.query(TeachingAssignment.subject_id)
            .filter(TeachingAssignment.teacher_id == user.id).distinct()}


def teacher_class_ids(user, subject_id=None):
    q = db.session.query(TeachingAssignment.class_id).filter(TeachingAssignment.teacher_id == user.id)
    if subject_id is not None:
        q = q.filter(TeachingAssignment.subject_id == subject_id)
    return {cid for (cid,) in q.distinct()}


def student_class_ids(user):
    return {cid for (cid,) in db.session.query(Enrollment.class_id)
            .join(SchoolClass, SchoolClass.id == Enrollment.class_id)
            .filter(Enrollment.student_id == user.id, SchoolClass.is_active.is_(True))}


def student_subject_ids(user):
    cids = student_class_ids(user)
    if not cids:
        return set()
    return {sid for (sid,) in db.session.query(TeachingAssignment.subject_id)
            .filter(TeachingAssignment.class_id.in_(cids)).distinct()}


def subject_ids_for(user):
    """Subjects a user works with. None = all (admin)."""
    if user.is_admin:
        return None
    if user.is_teacher:
        return teacher_subject_ids(user)
    return student_subject_ids(user)


def subjects_query(user):
    q = Subject.query.order_by(Subject.code)
    ids = subject_ids_for(user)
    return q if ids is None else q.filter(Subject.id.in_(ids or [-1]))


def can_manage_subject(user, subject_id):
    """Teachers manage content (documents, questions, units/topics) of their subjects."""
    if user.is_admin:
        return True
    return user.is_teacher and subject_id in teacher_subject_ids(user)


def classes_query(user):
    q = SchoolClass.query.order_by(SchoolClass.name)
    if user.is_admin:
        return q
    if user.is_teacher:
        return q.filter(SchoolClass.id.in_(teacher_class_ids(user) or [-1]))
    return q.filter(SchoolClass.id.in_(student_class_ids(user) or [-1]))


# ---------------------------------------------------------------------------
# Question documents (uploaded past papers)
# ---------------------------------------------------------------------------
def documents_query(user):
    q = QuestionDocument.query
    if user.is_admin:
        return q
    ids = subject_ids_for(user) or [-1]
    q = q.filter(QuestionDocument.subject_id.in_(ids))
    if user.is_student:
        q = q.filter(QuestionDocument.library_visible.is_(True),
                     QuestionDocument.extraction_status == QuestionDocument.STATUS_COMPLETED)
    return q


def can_view_document(user, doc):
    if user.is_admin:
        return True
    if user.is_teacher:
        return doc.subject_id in teacher_subject_ids(user)
    return bool(doc.library_visible and doc.subject_id in student_subject_ids(user))


def can_edit_document(user, doc):
    return can_manage_subject(user, doc.subject_id)


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------
def question_subject_id(q):
    if q.document_id and q.document:
        return q.document.subject_id
    if q.unit_id and q.unit:
        return q.unit.subject_id
    return None


def questions_query(user):
    """Question bank listing — staff only; students never browse the bank."""
    q = Question.query.outerjoin(QuestionDocument, Question.document_id == QuestionDocument.id) \
                      .outerjoin(Unit, Question.unit_id == Unit.id)
    if user.is_admin:
        return q
    if not user.is_teacher:
        return q.filter(db.false())
    ids = list(teacher_subject_ids(user)) or [-1]
    return q.filter(or_(QuestionDocument.subject_id.in_(ids),
                        db.and_(Question.document_id.is_(None), Unit.subject_id.in_(ids))))


def can_edit_question(user, q):
    sid = question_subject_id(q)
    if user.is_admin:
        return True
    return sid is not None and can_manage_subject(user, sid)


def can_view_question_figure(user, q):
    """Figures follow the question, or the library document they came from."""
    if can_edit_question(user, q):
        return True
    if user.is_student:
        sid = question_subject_id(q)
        if sid not in student_subject_ids(user):
            return False
        if q.visibility == 'practice':
            return True
        return bool(q.document and q.document.library_visible)
    return False


# ---------------------------------------------------------------------------
# Generated papers
# ---------------------------------------------------------------------------
def released_assignments_query(user, now=None):
    """Paper assignments a student can see: their classes, release time passed."""
    now = now or datetime.now()
    return PaperAssignment.query.filter(
        PaperAssignment.class_id.in_(student_class_ids(user) or [-1]),
        PaperAssignment.release_at <= now)


def papers_query(user):
    q = GeneratedQuestionPaper.query
    if user.is_admin:
        return q
    if user.is_teacher:
        return q.filter(GeneratedQuestionPaper.generated_by == user.id)
    released = [a.paper_id for a in released_assignments_query(user)]
    return q.filter(or_(
        db.and_(GeneratedQuestionPaper.generated_by == user.id, GeneratedQuestionPaper.kind == 'practice'),
        GeneratedQuestionPaper.id.in_(released or [-1])))


def can_view_paper(user, paper):
    if user.is_admin or paper.generated_by == user.id:
        return True
    if user.is_student:
        return released_assignments_query(user).filter(PaperAssignment.paper_id == paper.id).count() > 0
    return False


def can_delete_paper(user, paper):
    return user.is_admin or paper.generated_by == user.id


def can_publish(user, paper, class_id):
    """Publish a paper to a class: own paper (or admin), and the teacher
    teaches the paper's subject to that class."""
    if paper.kind == 'practice':
        return False
    if user.is_admin:
        return True
    return (user.is_teacher and paper.generated_by == user.id and
            class_id in teacher_class_ids(user, paper.subject_id))


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------
def students_query(user):
    """Students a user may see: admin all; teacher those in classes they teach."""
    q = User.query.filter(User.role == STUDENT)
    if user.is_admin:
        return q
    if user.is_teacher:
        cids = teacher_class_ids(user) or [-1]
        return q.join(Enrollment, Enrollment.student_id == User.id).filter(Enrollment.class_id.in_(cids))
    return q.filter(db.false())


def can_approve_student(user, student):
    if not student.is_student:
        return False
    if user.is_admin:
        return True
    if not user.is_teacher:
        return False
    cids = {e.class_id for e in student.enrollments}
    return bool(cids & teacher_class_ids(user))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def get_or_404(model, obj_id, check):
    """Load an object and enforce a can_* check; out of scope == not found."""
    obj = db.session.get(model, obj_id)
    if obj is None or not check(current_user, obj):
        abort(404)
    return obj


def audit(action, target=None, detail='', user=None):
    """Record who did what. Commits with the caller's transaction."""
    if target is not None and hasattr(target, '_get_current_object'):
        target = target._get_current_object()        # e.g. current_user proxy
    u = user if user is not None else (current_user if current_user and current_user.is_authenticated else None)
    entry = AuditLog(
        user_id=getattr(u, 'id', None),
        action=action[:60],
        target_type=type(target).__name__ if target is not None else None,
        target_id=getattr(target, 'id', None) if target is not None else None,
        detail=(detail or '')[:500],
        ip=(request.headers.get('X-Forwarded-For', request.remote_addr) or '')[:64] if request else None,
    )
    db.session.add(entry)
    return entry
