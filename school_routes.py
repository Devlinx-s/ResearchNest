"""
School routes: first-run setup, people and classes (admin), approvals and
class lists (teachers), publishing papers to classes, and the student area.
Every rule comes from permissions.py.
"""
import json
import os
import secrets
from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user
from sqlalchemy import desc, func

import permissions as P
from app import app, db
from forms import AdminUserForm, SetupForm
from models import (AcademicYear, AppSetting, AuditLog, Enrollment, GeneratedQuestionPaper,
                    PaperAssignment, Question, QuestionDocument, SchoolClass, Subject,
                    TeachingAssignment, Unit, User)
from permissions import ADMIN, STUDENT, TEACHER, audit, roles_required

STAFF = (TEACHER, ADMIN)
_JOIN_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'      # no 0/O, 1/I


def _csrf_ok():
    from routes import _csrf_ok as ok
    return ok()


def new_join_code(length=8):
    while True:
        code = ''.join(secrets.choice(_JOIN_ALPHABET) for _ in range(length))
        if not SchoolClass.query.filter_by(join_code=code).first():
            return code


def _parse_dt(value):
    """<input type=datetime-local> value -> datetime (or None)."""
    if not value:
        return None
    for fmt in ('%Y-%m-%dT%H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d'):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    return None


# ---------------------------------------------------------------------------
# First run
# ---------------------------------------------------------------------------
@app.route('/setup', methods=['GET', 'POST'])
def setup():
    """Create the first admin. Only works while no admin exists."""
    if db.session.query(User.id).filter(User.role == ADMIN).first():
        abort(404)
    form = SetupForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        user = User.query.filter(func.lower(User.email) == email).first() or User(email=email)
        user.first_name, user.last_name = form.first_name.data.strip(), (form.last_name.data or '').strip()
        user.set_role(ADMIN)
        user.status = User.STATUS_ACTIVE
        user.set_password(form.password.data)
        db.session.add(user)
        AppSetting.set('school_name', form.school_name.data.strip())
        if not AcademicYear.query.first():
            db.session.add(AcademicYear(name=str(datetime.now().year), is_current=True))
        db.session.flush()
        audit('setup_admin_created', user, user=user)
        db.session.commit()
        import routes
        routes._admin_exists = True
        login_user(user)
        flash('Admin account created. Next: add classes, subjects and teachers.', 'success')
        return redirect(url_for('admin_school'))
    return render_template('school/setup.html', form=form)


# ---------------------------------------------------------------------------
# Admin: school overview, years, classes, assignments
# ---------------------------------------------------------------------------
def current_year():
    return (AcademicYear.query.filter_by(is_current=True).first() or
            AcademicYear.query.order_by(desc(AcademicYear.name)).first())


@app.route('/admin/school')
@roles_required(ADMIN)
def admin_school():
    year = current_year()
    classes = SchoolClass.query.order_by(SchoolClass.is_active.desc(), SchoolClass.name).all()
    counts = dict(db.session.query(Enrollment.class_id, func.count(Enrollment.id))
                  .join(User, User.id == Enrollment.student_id)
                  .filter(User.status == User.STATUS_ACTIVE)
                  .group_by(Enrollment.class_id).all())
    pending = dict(db.session.query(Enrollment.class_id, func.count(Enrollment.id))
                   .join(User, User.id == Enrollment.student_id)
                   .filter(User.status == User.STATUS_PENDING)
                   .group_by(Enrollment.class_id).all())
    return render_template('school/admin_school.html',
                           years=AcademicYear.query.order_by(desc(AcademicYear.name)).all(),
                           year=year, classes=classes, counts=counts, pending=pending,
                           teachers=User.query.filter_by(role=TEACHER, status=User.STATUS_ACTIVE)
                           .order_by(User.first_name).all(),
                           subjects=Subject.query.order_by(Subject.code).all(),
                           assignments=TeachingAssignment.query.all(),
                           practice_limit=AppSetting.get('practice_daily_limit'),
                           school_name=AppSetting.get('school_name'),
                           now=datetime.now())


@app.route('/admin/settings', methods=['POST'])
@roles_required(ADMIN)
def admin_settings():
    if not _csrf_ok():
        abort(400)
    name = (request.form.get('school_name') or '').strip()
    limit = request.form.get('practice_daily_limit', type=int)
    if name:
        AppSetting.set('school_name', name[:120])
    if limit is not None and 0 <= limit <= 500:
        AppSetting.set('practice_daily_limit', limit)
    audit('settings_changed', None, f'name={name!r} limit={limit}')
    db.session.commit()
    flash('Settings saved.', 'success')
    return redirect(url_for('admin_school'))


@app.route('/admin/years', methods=['POST'])
@roles_required(ADMIN)
def admin_add_year():
    if not _csrf_ok():
        abort(400)
    name = (request.form.get('name') or '').strip()[:20]
    if not name:
        flash('Give the academic year a name, e.g. 2027.', 'error')
    elif AcademicYear.query.filter_by(name=name).first():
        flash(f'Academic year {name} already exists.', 'error')
    else:
        year = AcademicYear(name=name, is_current=not AcademicYear.query.first())
        db.session.add(year)
        db.session.flush()
        audit('year_added', year, name)
        db.session.commit()
        flash(f'Academic year {name} added.', 'success')
    return redirect(url_for('admin_school'))


@app.route('/admin/years/<int:year_id>/current', methods=['POST'])
@roles_required(ADMIN)
def admin_set_current_year(year_id):
    year = db.session.get(AcademicYear, year_id) or abort(404)
    if not _csrf_ok():
        abort(400)
    AcademicYear.query.update({'is_current': False})
    year.is_current = True
    audit('year_current', year, year.name)
    db.session.commit()
    flash(f'{year.name} is now the current academic year.', 'success')
    return redirect(url_for('admin_school'))


@app.route('/admin/classes', methods=['POST'])
@roles_required(ADMIN)
def admin_add_class():
    if not _csrf_ok():
        abort(400)
    name = (request.form.get('name') or '').strip()[:80]
    level = (request.form.get('level') or '').strip()[:40]
    year = db.session.get(AcademicYear, request.form.get('academic_year_id', type=int) or 0) or current_year()
    if not name or not year:
        flash('A class needs a name (and an academic year must exist).', 'error')
        return redirect(url_for('admin_school'))
    if SchoolClass.query.filter_by(name=name, academic_year_id=year.id).first():
        flash(f'{name} already exists in {year.name}.', 'error')
        return redirect(url_for('admin_school'))
    klass = SchoolClass(name=name, level=level, academic_year_id=year.id, join_code=new_join_code())
    db.session.add(klass)
    db.session.flush()
    audit('class_added', klass, f'{name} ({year.name})')
    db.session.commit()
    flash(f'Class {name} created. Join code: {klass.join_code}', 'success')
    return redirect(url_for('admin_school'))


@app.route('/admin/classes/<int:class_id>/update', methods=['POST'])
@roles_required(ADMIN)
def admin_update_class(class_id):
    klass = db.session.get(SchoolClass, class_id) or abort(404)
    if not _csrf_ok():
        abort(400)
    action = request.form.get('action')
    if action == 'rotate_code':
        klass.join_code = new_join_code()
        klass.join_enabled = True
        msg = f'New join code for {klass.name}: {klass.join_code}. The old code no longer works.'
    elif action == 'toggle_join':
        klass.join_enabled = not klass.join_enabled
        msg = f'Sign-up with the join code is {"on" if klass.join_enabled else "off"} for {klass.name}.'
    elif action == 'set_expiry':
        klass.join_expires_at = _parse_dt(request.form.get('join_expires_at'))
        msg = (f'Join code for {klass.name} expires {klass.join_expires_at:%d %b %Y %H:%M}.'
               if klass.join_expires_at else f'Join code for {klass.name} no longer expires.')
    elif action == 'toggle_active':
        klass.is_active = not klass.is_active
        msg = f'{klass.name} {"re-activated" if klass.is_active else "archived"}.'
    elif action == 'rename':
        name = (request.form.get('name') or '').strip()[:80]
        if not name:
            abort(400)
        klass.name, klass.level = name, (request.form.get('level') or '').strip()[:40]
        msg = f'Class renamed to {name}.'
    else:
        abort(400)
    audit(f'class_{action}', klass, klass.name)
    db.session.commit()
    flash(msg, 'success')
    return redirect(url_for('admin_school') + f'#class-{klass.id}')


@app.route('/admin/classes/<int:class_id>/slip')
@roles_required(ADMIN)
def admin_class_slip(class_id):
    """Printable join-code slip for a class."""
    klass = db.session.get(SchoolClass, class_id) or abort(404)
    return render_template('school/join_slip.html', klass=klass,
                           signup_url=url_for('signup', _external=True))


@app.route('/admin/assignments', methods=['POST'])
@roles_required(ADMIN)
def admin_add_assignment():
    if not _csrf_ok():
        abort(400)
    teacher = db.session.get(User, request.form.get('teacher_id', type=int) or 0)
    klass = db.session.get(SchoolClass, request.form.get('class_id', type=int) or 0)
    subject = db.session.get(Subject, request.form.get('subject_id', type=int) or 0)
    if not (teacher and teacher.is_teacher and klass and subject):
        flash('Choose a teacher, a class and a subject.', 'error')
    elif TeachingAssignment.query.filter_by(teacher_id=teacher.id, class_id=klass.id,
                                            subject_id=subject.id).first():
        flash('That assignment already exists.', 'info')
    else:
        ta = TeachingAssignment(teacher_id=teacher.id, class_id=klass.id, subject_id=subject.id)
        db.session.add(ta)
        db.session.flush()
        audit('assignment_added', ta, f'{teacher.email} {subject.code} {klass.name}')
        db.session.commit()
        flash(f'{teacher.full_name} now teaches {subject.name} to {klass.name}.', 'success')
    return redirect(url_for('admin_school') + '#assignments')


@app.route('/admin/assignments/<int:ta_id>/delete', methods=['POST'])
@roles_required(ADMIN)
def admin_delete_assignment(ta_id):
    ta = db.session.get(TeachingAssignment, ta_id) or abort(404)
    if not _csrf_ok():
        abort(400)
    audit('assignment_removed', ta, f'{ta.teacher.email} {ta.subject.code} {ta.school_class.name}')
    db.session.delete(ta)
    db.session.commit()
    flash('Assignment removed.', 'success')
    return redirect(url_for('admin_school') + '#assignments')


# ---------------------------------------------------------------------------
# Admin: users
# ---------------------------------------------------------------------------
def _user_form():
    form = AdminUserForm()
    form.class_id.choices = [(0, '—')] + [(c.id, c.name) for c in
                                          SchoolClass.query.filter_by(is_active=True).order_by(SchoolClass.name)]
    return form


@app.route('/admin/users', methods=['GET', 'POST'])
@roles_required(ADMIN)
def admin_users():
    form = _user_form()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        if User.query.filter(func.lower(User.email) == email).first():
            flash('An account with this email already exists.', 'error')
        elif form.role.data == STUDENT and not form.class_id.data:
            flash('Choose the class for a student account.', 'error')
        else:
            user = User(email=email, first_name=form.first_name.data.strip(),
                        last_name=(form.last_name.data or '').strip(),
                        admission_no=(form.admission_no.data or '').strip() or None,
                        status=User.STATUS_ACTIVE, must_change_password=True)
            user.set_role(form.role.data)
            user.set_password(form.password.data)
            db.session.add(user)
            db.session.flush()
            if user.is_student:
                db.session.add(Enrollment(student_id=user.id, class_id=form.class_id.data))
            audit('user_created', user, f'{user.role} {email}')
            db.session.commit()
            flash(f'{user.role.title()} account created for {user.full_name}. '
                  f'Give them the temporary password; they must change it at first login.', 'success')
            return redirect(url_for('admin_users'))
    elif request.method == 'POST':
        for field, errs in form.errors.items():
            flash(f'{getattr(form, field).label.text}: {errs[0]}', 'error')

    role = request.args.get('role')
    status = request.args.get('status')
    search = (request.args.get('q') or '').strip()
    q = User.query
    if role in User.ROLES:
        q = q.filter(User.role == role)
    if status in (User.STATUS_ACTIVE, User.STATUS_PENDING, User.STATUS_DISABLED):
        q = q.filter(User.status == status)
    if search:
        t = f'%{search}%'
        q = q.filter(db.or_(User.email.ilike(t), User.first_name.ilike(t), User.last_name.ilike(t),
                            User.admission_no.ilike(t)))
    page = request.args.get('page', 1, type=int)
    users = q.order_by(User.status == User.STATUS_ACTIVE, desc(User.created_at)) \
             .paginate(page=page, per_page=25, error_out=False)
    classes_of = {}
    for e in Enrollment.query.filter(Enrollment.student_id.in_([u.id for u in users.items] or [-1])):
        classes_of.setdefault(e.student_id, []).append(e.school_class.name)
    return render_template('school/admin_users.html', users=users, form=form,
                           classes_of=classes_of, filters={'role': role, 'status': status, 'q': search})


@app.route('/admin/users/<int:user_id>/update', methods=['POST'])
@roles_required(ADMIN)
def admin_update_user(user_id):
    user = db.session.get(User, user_id) or abort(404)
    if not _csrf_ok():
        abort(400)
    action = request.form.get('action')
    if user.id == current_user.id and action in ('disable', 'role'):
        flash('You cannot change your own role or deactivate yourself.', 'error')
        return redirect(url_for('admin_users'))
    if action == 'disable':
        if user.is_admin and User.query.filter_by(role=ADMIN, status=User.STATUS_ACTIVE).count() <= 1:
            flash('Keep at least one active admin.', 'error')
            return redirect(url_for('admin_users'))
        user.status = User.STATUS_DISABLED
        msg = f'{user.full_name} deactivated.'
    elif action in ('enable', 'approve'):
        user.status = User.STATUS_ACTIVE
        user.failed_logins, user.locked_until = 0, None
        msg = f'{user.full_name} is active.'
    elif action == 'role':
        new_role = request.form.get('role')
        if new_role not in User.ROLES:
            abort(400)
        if user.is_admin and new_role != ADMIN and \
                User.query.filter_by(role=ADMIN, status=User.STATUS_ACTIVE).count() <= 1:
            flash('Keep at least one active admin.', 'error')
            return redirect(url_for('admin_users'))
        old = user.role
        user.set_role(new_role)
        if new_role != TEACHER:
            TeachingAssignment.query.filter_by(teacher_id=user.id).delete()
        if new_role != STUDENT:
            Enrollment.query.filter_by(student_id=user.id).delete()
        msg = f'{user.full_name}: {old} → {new_role}.'
    elif action == 'reset_password':
        temp = request.form.get('password') or ''
        if len(temp) < 8 or not any(c.isdigit() for c in temp) or not any(c.isalpha() for c in temp):
            flash('Temporary password: at least 8 characters with a letter and a number.', 'error')
            return redirect(url_for('admin_users'))
        user.set_password(temp)
        user.must_change_password = True
        user.failed_logins, user.locked_until = 0, None
        msg = f'Password reset for {user.full_name}; they must change it at next login.'
    elif action == 'move_class' and user.is_student:
        klass = db.session.get(SchoolClass, request.form.get('class_id', type=int) or 0) or abort(400)
        Enrollment.query.filter_by(student_id=user.id).delete()
        db.session.add(Enrollment(student_id=user.id, class_id=klass.id))
        msg = f'{user.full_name} moved to {klass.name}.'
    else:
        abort(400)
    audit(f'user_{action}', user, msg)
    db.session.commit()
    flash(msg, 'success')
    return redirect(request.referrer if (request.referrer or '').startswith(request.host_url)
                    else url_for('admin_users'))


@app.route('/admin/audit')
@roles_required(ADMIN)
def admin_audit():
    page = request.args.get('page', 1, type=int)
    q = AuditLog.query
    if request.args.get('action'):
        q = q.filter(AuditLog.action.ilike(f"%{request.args['action']}%"))
    if request.args.get('user_id', type=int):
        q = q.filter(AuditLog.user_id == request.args.get('user_id', type=int))
    logs = q.order_by(desc(AuditLog.created_at)).paginate(page=page, per_page=50, error_out=False)
    return render_template('school/admin_audit.html', logs=logs)


# ---------------------------------------------------------------------------
# Teachers (and admin): classes, students, approvals
# ---------------------------------------------------------------------------
@app.route('/classes')
@roles_required(*STAFF)
def my_classes():
    classes = P.classes_query(current_user).filter(SchoolClass.is_active.is_(True)).all()
    teaching = {}
    for ta in TeachingAssignment.query.filter(TeachingAssignment.class_id.in_([c.id for c in classes] or [-1])):
        if current_user.is_admin or ta.teacher_id == current_user.id:
            teaching.setdefault(ta.class_id, []).append(ta)
    return render_template('school/my_classes.html', classes=classes, teaching=teaching)


@app.route('/classes/<int:class_id>')
@roles_required(*STAFF)
def class_detail(class_id):
    klass = db.session.get(SchoolClass, class_id)
    if not klass or klass.id not in {c.id for c in P.classes_query(current_user)}:
        abort(404)
    students = (User.query.join(Enrollment, Enrollment.student_id == User.id)
                .filter(Enrollment.class_id == klass.id, User.role == STUDENT)
                .order_by(User.status != User.STATUS_PENDING, User.first_name).all())
    since = datetime.now() - timedelta(days=30)
    practice = dict(db.session.query(GeneratedQuestionPaper.generated_by, func.count(GeneratedQuestionPaper.id))
                    .filter(GeneratedQuestionPaper.kind == 'practice',
                            GeneratedQuestionPaper.generated_at >= since,
                            GeneratedQuestionPaper.generated_by.in_([s.id for s in students] or [-1]))
                    .group_by(GeneratedQuestionPaper.generated_by).all())
    assignments = (PaperAssignment.query.filter_by(class_id=klass.id)
                   .order_by(desc(PaperAssignment.release_at)).all())
    if current_user.is_teacher:
        assignments = [a for a in assignments if a.published_by == current_user.id]
    return render_template('school/class_detail.html', klass=klass, students=students,
                           practice=practice, assignments=assignments, now=datetime.now())


@app.route('/students/<int:user_id>/decide', methods=['POST'])
@roles_required(*STAFF)
def decide_student(user_id):
    """Approve or reject a pending student (teacher of their class, or admin)."""
    student = db.session.get(User, user_id)
    if not student or not P.can_approve_student(current_user, student):
        abort(404)
    if not _csrf_ok():
        abort(400)
    decision = request.form.get('decision')
    if decision == 'approve':
        student.status = User.STATUS_ACTIVE
        audit('student_approved', student)
        flash(f'{student.full_name} approved and can now log in.', 'success')
    elif decision == 'reject':
        student.status = User.STATUS_DISABLED
        audit('student_rejected', student)
        flash(f'{student.full_name} rejected.', 'info')
    else:
        abort(400)
    db.session.commit()
    back = request.form.get('back')
    return redirect(back if back and back.startswith('/') and not back.startswith('//') else url_for('my_classes'))


# ---------------------------------------------------------------------------
# Publishing generated papers to classes
# ---------------------------------------------------------------------------
@app.route('/generated-papers/<int:paper_id>/publish', methods=['POST'])
@roles_required(*STAFF)
def publish_paper(paper_id):
    paper = db.session.get(GeneratedQuestionPaper, paper_id)
    if not paper or not (current_user.is_admin or paper.generated_by == current_user.id):
        abort(404)
    if not _csrf_ok():
        abort(400)
    class_id = request.form.get('class_id', type=int) or 0
    klass = db.session.get(SchoolClass, class_id)
    if not klass or not P.can_publish(current_user, paper, class_id):
        abort(404)
    release_at = _parse_dt(request.form.get('release_at')) or datetime.now()
    due_at = _parse_dt(request.form.get('due_at'))
    if due_at and due_at < release_at:
        flash('The due date must be after the release time.', 'error')
        return redirect(url_for('my_generated_papers'))
    pa = PaperAssignment.query.filter_by(paper_id=paper.id, class_id=klass.id).first()
    if pa is None:
        pa = PaperAssignment(paper_id=paper.id, class_id=klass.id, published_by=current_user.id)
        db.session.add(pa)
    pa.release_at, pa.due_at = release_at, due_at
    pa.instructions = (request.form.get('instructions') or '').strip()[:2000]
    db.session.flush()
    audit('paper_published', pa, f'{paper.title} -> {klass.name} from {release_at:%Y-%m-%d %H:%M}')
    db.session.commit()
    when = 'now' if release_at <= datetime.now() else f'on {release_at:%d %b %Y at %H:%M}'
    flash(f'"{paper.title}" published to {klass.name}; students see it {when}.', 'success')
    return redirect(url_for('my_generated_papers'))


@app.route('/paper-assignments/<int:pa_id>/unpublish', methods=['POST'])
@roles_required(*STAFF)
def unpublish_paper(pa_id):
    pa = db.session.get(PaperAssignment, pa_id)
    if not pa or not (current_user.is_admin or pa.published_by == current_user.id):
        abort(404)
    if not _csrf_ok():
        abort(400)
    audit('paper_unpublished', pa, f'{pa.paper.title} from {pa.school_class.name}')
    db.session.delete(pa)
    db.session.commit()
    flash('Paper withdrawn from the class.', 'success')
    return redirect(request.referrer if (request.referrer or '').startswith(request.host_url)
                    else url_for('my_generated_papers'))


# ---------------------------------------------------------------------------
# Students
# ---------------------------------------------------------------------------
def _practice_used_today(user):
    start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return GeneratedQuestionPaper.query.filter(
        GeneratedQuestionPaper.generated_by == user.id,
        GeneratedQuestionPaper.kind == 'practice',
        GeneratedQuestionPaper.generated_at >= start).count()


def _practice_limit():
    try:
        return int(AppSetting.get('practice_daily_limit') or 20)
    except ValueError:
        return 20


def _practice_counts(subject_ids):
    """Practice questions available per subject."""
    if not subject_ids:
        return {}
    rows = (db.session.query(QuestionDocument.subject_id, func.count(Question.id))
            .join(Question, Question.document_id == QuestionDocument.id)
            .filter(Question.visibility == 'practice', QuestionDocument.subject_id.in_(subject_ids))
            .group_by(QuestionDocument.subject_id).all())
    out = dict(rows)
    for sid, n in (db.session.query(Unit.subject_id, func.count(Question.id))
                   .join(Question, Question.unit_id == Unit.id)
                   .filter(Question.document_id.is_(None), Question.visibility == 'practice',
                           Unit.subject_id.in_(subject_ids))
                   .group_by(Unit.subject_id).all()):
        out[sid] = out.get(sid, 0) + n
    return out


@app.route('/student')
@roles_required(STUDENT)
def student_dashboard():
    user = current_user
    classes = P.classes_query(user).all()
    subjects = P.subjects_query(user).all()
    now = datetime.now()
    released = (P.released_assignments_query(user, now)
                .order_by(desc(PaperAssignment.release_at)).limit(8).all())
    library_count = P.documents_query(user).count()
    practice = (GeneratedQuestionPaper.query
                .filter_by(generated_by=user.id, kind='practice')
                .order_by(desc(GeneratedQuestionPaper.generated_at)).limit(5).all())
    return render_template('school/student_dashboard.html', classes=classes, subjects=subjects,
                           released=released, library_count=library_count, practice=practice,
                           practice_counts=_practice_counts([s.id for s in subjects]),
                           used=_practice_used_today(user), limit=_practice_limit(), now=now)


@app.route('/student/papers')
@roles_required(STUDENT)
def student_papers():
    assignments = (P.released_assignments_query(current_user)
                   .order_by(desc(PaperAssignment.release_at)).all())
    return render_template('school/student_papers.html', assignments=assignments, now=datetime.now())


@app.route('/library')
@roles_required(STUDENT, TEACHER, ADMIN)
def library():
    """Past papers marked for students (staff see what students see)."""
    subject_id = request.args.get('subject_id', type=int)
    q = P.documents_query(current_user).filter(
        QuestionDocument.library_visible.is_(True),
        QuestionDocument.extraction_status == QuestionDocument.STATUS_COMPLETED)
    if subject_id:
        q = q.filter(QuestionDocument.subject_id == subject_id)
    docs = q.order_by(QuestionDocument.subject_id, desc(QuestionDocument.academic_year),
                      desc(QuestionDocument.uploaded_at)).all()
    return render_template('school/library.html', docs=docs,
                           subjects=P.subjects_query(current_user).all(), subject_id=subject_id)


@app.route('/student/practice', methods=['GET', 'POST'])
@roles_required(STUDENT)
def student_practice():
    from question_processor import QuestionExtractor
    user = current_user
    subjects = P.subjects_query(user).all()
    limit, used = _practice_limit(), _practice_used_today(user)
    if request.method == 'POST':
        if not _csrf_ok():
            abort(400)
        subject_id = request.form.get('subject_id', type=int) or 0
        if subject_id not in {s.id for s in subjects}:
            abort(404)
        if used >= limit:
            flash(f'You have reached today\'s limit of {limit} practice papers. Try again tomorrow.', 'warning')
            return redirect(url_for('student_practice'))
        unit_ids = [u.id for u in Unit.query.filter(
            Unit.subject_id == subject_id,
            Unit.id.in_([int(i) for i in request.form.getlist('unit_ids') if i.isdigit()] or [-1]))]
        marks = max(5, min(request.form.get('total_marks', type=int) or 30, 100))
        minutes = max(10, min(request.form.get('duration_minutes', type=int) or 60, 240))
        subject = db.session.get(Subject, subject_id)
        title = f'Practice – {subject.name}'
        try:
            result = QuestionExtractor().generate_question_paper(
                subject_id=subject_id, unit_ids=unit_ids or None, topic_ids=None,
                total_marks=marks, difficulty_distribution={'easy': 0.3, 'medium': 0.5, 'hard': 0.2},
                title=title, duration_minutes=minutes, practice_only=True)
        except Exception:
            app.logger.exception('Practice paper generation failed')
            result = None
        if not result:
            flash('There are not enough practice questions for that choice yet. '
                  'Try another subject or fewer units, or ask your teacher to share more questions.', 'warning')
            return redirect(url_for('student_practice'))
        filename, file_path, info = result
        paper = GeneratedQuestionPaper(
            title=title, subject_id=subject_id,
            unit_ids=json.dumps(unit_ids) if unit_ids else None,
            total_marks=info['selected_marks'], duration_minutes=minutes,
            filename=filename, file_path=file_path, generated_by=user.id,
            kind='practice', question_ids=json.dumps(info['question_ids']))
        db.session.add(paper)
        db.session.commit()
        flash(f'Practice paper ready: {len(info["question_ids"])} questions, {info["selected_marks"]} marks.',
              'success')
        return redirect(url_for('student_practice', new=paper.id))

    units = {s.id: Unit.query.filter_by(subject_id=s.id).order_by(Unit.order_index).all() for s in subjects}
    papers = (GeneratedQuestionPaper.query.filter_by(generated_by=user.id, kind='practice')
              .order_by(desc(GeneratedQuestionPaper.generated_at)).limit(50).all())
    return render_template('school/student_practice.html', subjects=subjects, units=units,
                           papers=papers, used=used, limit=limit,
                           practice_counts=_practice_counts([s.id for s in subjects]))
