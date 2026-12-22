from datetime import datetime, timedelta
from flask import (render_template, request, flash, redirect, url_for,
                   send_file, jsonify, session, current_app, json, abort)
from flask_login import current_user, login_user, logout_user
from sqlalchemy import desc, func
import os
import uuid
import traceback
from threading import Thread
from werkzeug.utils import secure_filename

from app import app, db, socketio
from auth import require_login, require_admin
from models import (ResearchPaper, Department, User, DownloadLog, Keyword,
                    QuestionDocument, Question, Subject, Unit, Topic,
                    GeneratedQuestionPaper)
from forms import (UploadPaperForm, SearchForm, UserProfileForm, LoginForm,
                   SignupForm, ChangePasswordForm, UploadQuestionDocumentForm,
                   GenerateQuestionPaperForm, SubjectManagementForm,
                   UnitManagementForm, TopicManagementForm, ManualQuestionForm)
from utils import (extract_pdf_metadata, extract_keywords_from_text,
                   save_uploaded_file, format_file_size, allowed_file,
                   generate_unique_filename)
from question_processor import QuestionExtractor, infer_difficulty
from flask_wtf.csrf import generate_csrf, validate_csrf
from wtforms.validators import ValidationError as _CSRFError



@app.before_request
def make_session_permanent():
    session.permanent = True


@app.context_processor
def inject_user():
    return dict(current_user=current_user, csrf_token=generate_csrf)


def _csrf_ok():
    token = request.form.get('csrf_token') or request.headers.get('X-CSRFToken')
    try:
        validate_csrf(token)
        return True
    except _CSRFError:
        return False


def _can_edit_document(doc):
    return current_user.is_admin or doc.uploader_id == current_user.id


def _start_extraction(doc_id, replace_existing=False):
    t = Thread(target=process_question_document_async,
               args=(current_app._get_current_object(), doc_id, replace_existing))
    t.daemon = True
    t.start()


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data).first()
        if user and user.check_password(form.password.data):
            login_user(user)
            flash(f'Welcome back, {user.first_name}!', 'success')
            next_page = request.args.get('next')
            return redirect(next_page) if next_page else redirect(url_for('index'))
        flash('Invalid email or password.', 'error')
    return render_template('login.html', form=form)


@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    form = SignupForm()
    if form.validate_on_submit():
        if User.query.filter_by(email=form.email.data).first():
            flash('Email already registered.', 'error')
            return render_template('signup.html', form=form)
        user = User(
            email=form.email.data,
            first_name=form.first_name.data,
            last_name=form.last_name.data or '',
            department=form.department.data or '',
            year=form.year.data,
        )
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()
        flash('Registration successful! You can now log in.', 'success')
        return redirect(url_for('login'))
    return render_template('signup.html', form=form)


@app.route('/logout')
def logout():
    logout_user()
    flash('Logged out successfully.', 'success')
    return redirect(url_for('index'))


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------
@app.route('/')
def index():
    if current_user.is_authenticated:
        recent_papers = (ResearchPaper.query
                         .filter_by(status='approved')
                         .order_by(desc(ResearchPaper.uploaded_at))
                         .limit(5).all())
        total_papers = ResearchPaper.query.filter_by(status='approved').count()
        total_downloads = (db.session.query(func.sum(ResearchPaper.download_count))
                           .scalar() or 0)
        popular_papers = (ResearchPaper.query
                          .filter_by(status='approved')
                          .order_by(desc(ResearchPaper.download_count))
                          .limit(5).all())
        # question bank overview
        q_total = db.session.query(func.count(Question.id)).scalar() or 0
        q_uncat = db.session.query(func.count(Question.id)).filter(Question.unit_id.is_(None)).scalar() or 0
        n_docs = db.session.query(func.count(QuestionDocument.id)).scalar() or 0
        per_subject = dict(db.session.query(QuestionDocument.subject_id, func.count(Question.id))
                           .join(Question, Question.document_id == QuestionDocument.id)
                           .group_by(QuestionDocument.subject_id).all())
        units_per_subject = dict(db.session.query(Unit.subject_id, func.count(Unit.id))
                                 .group_by(Unit.subject_id).all())
        subject_stats = sorted(
            [{'subject': sub, 'questions': per_subject.get(sub.id, 0), 'units': units_per_subject.get(sub.id, 0)}
             for sub in Subject.query.order_by(Subject.code).all()],
            key=lambda r: (-r['questions'], r['subject'].code))
        gen_q = GeneratedQuestionPaper.query
        if not current_user.is_admin:
            gen_q = gen_q.filter_by(generated_by=current_user.id)
        recent_generated = gen_q.order_by(desc(GeneratedQuestionPaper.generated_at)).limit(5).all()
        return render_template('index.html',
                               recent_papers=recent_papers,
                               popular_papers=popular_papers,
                               total_papers=total_papers,
                               total_downloads=total_downloads,
                               q_total=q_total, q_uncat=q_uncat, n_docs=n_docs,
                               n_generated=gen_q.count(),
                               subject_stats=subject_stats,
                               recent_generated=recent_generated)
    return render_template('index.html')


# ---------------------------------------------------------------------------
# Research paper upload / search / download
# ---------------------------------------------------------------------------
@app.route('/upload', methods=['GET', 'POST'])
@require_login
def upload_paper():
    form = UploadPaperForm()
    if form.validate_on_submit():
        file = form.file.data
        department = Department.query.get(form.department_id.data)
        if not department:
            flash('Invalid department selected.', 'error')
            return render_template('upload.html', form=form)

        filename, file_path = save_uploaded_file(
            file, None, department.name,
            form.publication_year.data or datetime.now().year
        )
        if not filename:
            flash('Error saving file. Please try again.', 'error')
            return render_template('upload.html', form=form)

        extracted_metadata = extract_pdf_metadata(file_path)
        title = (form.title.data or '').strip() or extracted_metadata.get('title', '')
        authors = (form.authors.data or '').strip() or extracted_metadata.get('authors', '')
        keywords = (form.keywords.data or '').strip() or extracted_metadata.get('keywords', '')
        abstract = (form.abstract.data or '').strip() or extracted_metadata.get('abstract', '')

        if not keywords and abstract:
            keywords = ', '.join(extract_keywords_from_text(abstract)[:5])

        if not title:
            flash('Title is required.', 'error')
            if os.path.exists(file_path):
                os.remove(file_path)
            return render_template('upload.html', form=form)
        if not authors:
            flash('Authors field is required.', 'error')
            if os.path.exists(file_path):
                os.remove(file_path)
            return render_template('upload.html', form=form)

        paper = ResearchPaper(
            title=title, authors=authors, abstract=abstract or '',
            keywords=keywords or '', filename=filename,
            original_filename=file.filename, file_path=file_path,
            file_size=os.path.getsize(file_path) if os.path.exists(file_path) else 0,
            publication_year=form.publication_year.data or datetime.now().year,
            department_id=department.id, uploader_id=current_user.id,
            status='approved',
        )
        db.session.add(paper)
        db.session.commit()

        for kw in [k.strip().lower() for k in (keywords or '').split(',') if k.strip()]:
            obj = Keyword.query.filter_by(name=kw).first()
            if obj:
                obj.frequency += 1
            else:
                db.session.add(Keyword(name=kw, frequency=1))
        db.session.commit()

        flash('Paper uploaded successfully!', 'success')
        return redirect(url_for('paper_detail', id=paper.id))
    return render_template('upload.html', form=form)


@app.route('/bulk-upload', methods=['POST'])
@require_login
def bulk_upload_papers():
    if 'files' not in request.files:
        return jsonify({'success': False, 'error': 'No files uploaded'}), 400
    files = request.files.getlist('files')
    if not files or files[0].filename == '':
        return jsonify({'success': False, 'error': 'No files selected'}), 400
    try:
        form_data = json.loads(request.form.get('form_data', '{}'))
        department_id = int(form_data.get('department_id', 0))
        publication_year = int(form_data.get('publication_year', datetime.now().year))
        department = Department.query.get(department_id)
        if not department:
            return jsonify({'success': False, 'error': 'Invalid department'}), 400

        success_count = 0
        errors = []
        for file in files:
            if not (file and allowed_file(file.filename)):
                errors.append(f"{getattr(file, 'filename', '?')}: invalid type")
                continue
            try:
                filename, file_path = save_uploaded_file(file, None, department.name, publication_year)
                if not filename:
                    errors.append(f"{file.filename}: save failed")
                    continue
                meta = extract_pdf_metadata(file_path)
                title = form_data.get('title', '').strip() or meta.get('title', '')
                authors = form_data.get('authors', '').strip() or meta.get('authors', '')
                if not title or not authors:
                    errors.append(f"{file.filename}: missing title/authors")
                    if os.path.exists(file_path):
                        os.remove(file_path)
                    continue
                p = ResearchPaper(
                    title=title, authors=authors,
                    abstract=meta.get('abstract', ''), keywords=meta.get('keywords', ''),
                    filename=filename, original_filename=file.filename,
                    file_path=file_path,
                    file_size=os.path.getsize(file_path),
                    publication_year=publication_year,
                    department_id=department.id, uploader_id=current_user.id,
                    status='approved',
                )
                db.session.add(p)
                db.session.commit()
                success_count += 1
            except Exception as e:
                db.session.rollback()
                errors.append(f"{file.filename}: {e}")
        return jsonify({
            'success': success_count > 0,
            'processed': success_count,
            'total': len(files),
            'errors': errors,
            'message': f'Uploaded {success_count}/{len(files)} files.',
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/search')
def search():
    form = SearchForm(request.args)
    query = ResearchPaper.query.filter_by(status='approved')
    if form.query.data:
        t = f"%{form.query.data}%"
        query = query.filter(db.or_(
            ResearchPaper.title.ilike(t), ResearchPaper.authors.ilike(t),
            ResearchPaper.keywords.ilike(t), ResearchPaper.abstract.ilike(t),
        ))
    if form.department_id.data and form.department_id.data != 0:
        query = query.filter_by(department_id=form.department_id.data)
    if form.year_from.data:
        query = query.filter(ResearchPaper.publication_year >= form.year_from.data)
    if form.year_to.data:
        query = query.filter(ResearchPaper.publication_year <= form.year_to.data)
    if form.keywords.data:
        for term in [k.strip() for k in form.keywords.data.split(',') if k.strip()]:
            query = query.filter(ResearchPaper.keywords.ilike(f"%{term}%"))

    page = request.args.get('page', 1, type=int)
    pag = query.order_by(desc(ResearchPaper.uploaded_at)).paginate(
        page=page, per_page=10, error_out=False)
    return render_template('search.html', form=form, papers=pag.items,
                           pagination=pag, total_results=pag.total,
                           format_file_size=format_file_size)


@app.route('/paper/<int:id>')
def paper_detail(id):
    paper = ResearchPaper.query.get_or_404(id)
    if paper.status != 'approved':
        if not current_user.is_authenticated:
            return render_template('403.html'), 403
        if paper.uploader_id != current_user.id and not current_user.is_admin:
            return render_template('403.html'), 403
    return render_template('paper_detail.html', paper=paper, format_file_size=format_file_size)


@app.route('/download/<int:id>')
@require_login
def download_paper(id):
    paper = ResearchPaper.query.get_or_404(id)
    if paper.status != 'approved' and paper.uploader_id != current_user.id and not current_user.is_admin:
        return render_template('403.html'), 403
    if not os.path.exists(paper.file_path):
        flash('File not found.', 'error')
        return redirect(url_for('paper_detail', id=id))
    db.session.add(DownloadLog(paper_id=paper.id, user_id=current_user.id,
                                ip_address=request.remote_addr,
                                user_agent=request.headers.get('User-Agent', '')[:500]))
    paper.download_count += 1
    db.session.commit()
    return send_file(paper.file_path, as_attachment=True,
                     download_name=paper.original_filename, mimetype='application/pdf')


@app.route('/my-papers')
@require_login
def my_papers():
    papers = (ResearchPaper.query
              .filter_by(uploader_id=current_user.id)
              .order_by(desc(ResearchPaper.uploaded_at)).all())
    return render_template('my_papers.html', papers=papers, format_file_size=format_file_size)


@app.route('/profile', methods=['GET', 'POST'])
@require_login
def profile():
    form = UserProfileForm(obj=current_user)
    if form.validate_on_submit():
        current_user.first_name = form.first_name.data
        current_user.last_name = form.last_name.data
        current_user.department = form.department.data
        current_user.year = form.year.data
        db.session.commit()
        flash('Profile updated successfully!', 'success')
        return redirect(url_for('profile'))
    return render_template('profile.html', form=form, user=current_user)


@app.route('/change-password', methods=['GET', 'POST'])
@require_login
def change_password():
    form = ChangePasswordForm()
    if form.validate_on_submit():
        if current_user.check_password(form.current_password.data):
            current_user.set_password(form.new_password.data)
            db.session.commit()
            flash('Password changed successfully!', 'success')
            return redirect(url_for('profile'))
        flash('Current password is incorrect.', 'error')
    return render_template('change_password.html', form=form)


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------
@app.route('/admin')
@require_admin
def admin_dashboard():
    return render_template('admin_dashboard.html',
                           total_papers=ResearchPaper.query.count(),
                           total_users=User.query.count(),
                           total_downloads=db.session.query(func.sum(ResearchPaper.download_count)).scalar() or 0,
                           pending_papers=ResearchPaper.query.filter_by(status='pending').count(),
                           recent_papers=ResearchPaper.query.order_by(desc(ResearchPaper.uploaded_at)).limit(5).all())


@app.route('/admin/papers')
@require_admin
def admin_papers():
    status_filter = request.args.get('status', 'all')
    page = request.args.get('page', 1, type=int)
    q = ResearchPaper.query
    if status_filter != 'all':
        q = q.filter_by(status=status_filter)
    pag = q.order_by(desc(ResearchPaper.uploaded_at)).paginate(page=page, per_page=20, error_out=False)
    return render_template('admin_papers.html', papers=pag,
                           status_filter=status_filter, format_file_size=format_file_size)


@app.route('/admin/users')
@require_admin
def admin_users():
    page = request.args.get('page', 1, type=int)
    pag = User.query.order_by(desc(User.created_at)).paginate(page=page, per_page=20, error_out=False)
    return render_template('admin_users.html', users=pag, form=SignupForm())


@app.route('/admin/users/add', methods=['GET', 'POST'])
@require_admin
def admin_add_user():
    form = SignupForm()
    if form.validate_on_submit():
        if User.query.filter_by(email=form.email.data).first():
            flash('Email already registered.', 'error')
            return redirect(url_for('admin_users'))
        user = User(email=form.email.data, first_name=form.first_name.data,
                    last_name=form.last_name.data or '', department=form.department.data or '',
                    year=form.year.data)
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()
        flash('User added successfully!', 'success')
        return redirect(url_for('admin_users'))
    page = request.args.get('page', 1, type=int)
    pag = User.query.order_by(desc(User.created_at)).paginate(page=page, per_page=20, error_out=False)
    return render_template('admin_users.html', users=pag, form=form)


@app.route('/admin/users/delete/<int:user_id>', methods=['POST'])
@require_admin
def admin_delete_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash('Cannot delete your own account.', 'error')
        return redirect(url_for('admin_users'))
    db.session.delete(user)
    db.session.commit()
    flash('User deleted.', 'success')
    return redirect(url_for('admin_users'))


@app.route('/admin/approve/<int:id>')
@require_admin
def approve_paper(id):
    paper = ResearchPaper.query.get_or_404(id)
    paper.status = 'approved'
    paper.approved_at = datetime.now()
    db.session.commit()
    flash(f'Paper "{paper.title}" approved!', 'success')
    return redirect(url_for('admin_papers'))


@app.route('/admin/reject/<int:id>')
@require_admin
def reject_paper(id):
    paper = ResearchPaper.query.get_or_404(id)
    paper.status = 'rejected'
    db.session.commit()
    flash(f'Paper "{paper.title}" rejected.', 'warning')
    return redirect(url_for('admin_papers'))


@app.route('/admin/toggle-admin/<user_id>')
@require_admin
def toggle_user_admin(user_id):
    user = User.query.get_or_404(user_id)
    user.is_admin = not user.is_admin
    db.session.commit()
    flash(f'Admin {"granted" if user.is_admin else "revoked"} for {user.email}', 'success')
    return redirect(url_for('admin_users'))


# Analytics API
@app.route('/api/analytics/papers-by-department')
@require_admin
def api_papers_by_department():
    results = (db.session.query(Department.name, func.count(ResearchPaper.id))
               .join(ResearchPaper, Department.id == ResearchPaper.department_id)
               .filter(ResearchPaper.status == 'approved')
               .group_by(Department.name).all())
    return jsonify({'labels': [r[0] for r in results], 'data': [r[1] for r in results]})


@app.route('/api/analytics/uploads-by-month')
@require_admin
def api_uploads_by_month():
    results = (db.session.query(
        func.strftime('%Y-%m', ResearchPaper.uploaded_at).label('month'),
        func.count(ResearchPaper.id))
               .filter(ResearchPaper.status == 'approved')
               .group_by('month').order_by('month').all())
    return jsonify({'labels': [r[0] for r in results], 'data': [r[1] for r in results]})


@app.route('/api/analytics/downloads-by-month')
@require_admin
def api_downloads_by_month():
    results = (db.session.query(
        func.strftime('%Y-%m', DownloadLog.downloaded_at).label('month'),
        func.count(DownloadLog.id))
               .group_by('month').order_by('month').all())
    return jsonify({'labels': [r[0] for r in results], 'data': [r[1] for r in results]})


@app.route('/api/analytics/top-keywords')
@require_admin
def api_top_keywords():
    kws = Keyword.query.order_by(desc(Keyword.frequency)).limit(10).all()
    return jsonify({'labels': [k.name for k in kws], 'data': [k.frequency for k in kws]})


# ---------------------------------------------------------------------------
# Question documents
# ---------------------------------------------------------------------------
@app.route('/questions')
@require_login
def question_documents():
    page = request.args.get('page', 1, type=int)
    subject_id = request.args.get('subject_id', type=int)
    q = QuestionDocument.query
    if subject_id:
        q = q.filter_by(subject_id=subject_id)
    docs = q.order_by(desc(QuestionDocument.uploaded_at)).paginate(
        page=page, per_page=10, error_out=False)
    subjects = Subject.query.order_by(Subject.code).all()
    ids = [d.id for d in docs.items]
    uncat = dict(db.session.query(Question.document_id, func.count(Question.id))
                 .filter(Question.document_id.in_(ids), Question.unit_id.is_(None))
                 .group_by(Question.document_id).all()) if ids else {}
    return render_template('questions/list.html', documents=docs, subjects=subjects, uncat=uncat)


# ---- background task ----------------------------------------------------
def process_question_document_async(flask_app, doc_id, replace_existing=False):
    """Runs in a daemon thread; QuestionExtractor reports progress to the DB."""
    with flask_app.app_context():
        try:
            QuestionExtractor().process_document(doc_id, replace_existing=replace_existing)
        except Exception as e:
            flask_app.logger.error(f"Background task error for doc {doc_id}: {e}", exc_info=True)
            try:
                db.session.rollback()
                doc = db.session.get(QuestionDocument, doc_id)
                if doc:
                    doc.update_status(QuestionDocument.STATUS_FAILED, str(e)[:200], 100)
            except Exception:
                pass
        finally:
            db.session.remove()


@app.route('/questions/upload', methods=['GET', 'POST'])
@require_login
def upload_question_document():
    form = UploadQuestionDocumentForm()
    form.subject_id.choices = [(s.id, s.name) for s in Subject.query.order_by('name').all()]

    if form.validate_on_submit():
        try:
            file = form.file.data
            subject = Subject.query.get(form.subject_id.data)
            filename, file_path = _save_question_document_file(file, subject, form.academic_year.data)

            if not filename or not file_path or not os.path.exists(file_path):
                flash('Failed to save the uploaded file.', 'error')
                return render_template('questions/upload.html', form=form)

            doc = QuestionDocument(
                title=form.title.data or f"{subject.name} – {form.document_type.data}",
                filename=filename,
                original_filename=file.filename,
                file_path=file_path,
                file_size=os.path.getsize(file_path),
                subject_id=subject.id,
                document_type=form.document_type.data,
                academic_year=form.academic_year.data,
                semester=form.semester.data,
                uploader_id=current_user.id,
                extraction_status='pending',
                status='approved',   # auto-approve so questions are usable
                total_questions=0,
            )
            db.session.add(doc)
            db.session.commit()

            _start_extraction(doc.id)

            flash('Document uploaded! Extraction is running in the background.', 'success')
            return redirect(url_for('question_extraction_status', document_id=doc.id))

        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Upload error: {e}", exc_info=True)
            flash('An error occurred during upload. Please try again.', 'error')

    return render_template('questions/upload.html', form=form)


# ---------------------------------------------------------------------------
# Status endpoints  (TWO routes, same handler — fixes the URL mismatch bug)
# ---------------------------------------------------------------------------
def _doc_status_response(document_id):
    """Shared logic for both status endpoint URLs."""
    doc = QuestionDocument.query.get(document_id)
    if not doc:
        return jsonify({'status': 'error', 'message': 'Document not found'}), 404
    if not current_user.is_admin and doc.uploader_id != current_user.id:
        return jsonify({'status': 'error', 'message': 'Forbidden'}), 403

    info = doc.get_status_info()
    n_questions = db.session.query(func.count(Question.id)).filter(Question.document_id == doc.id).scalar() or 0
    start, end = doc.extraction_started_at, doc.processed_at
    elapsed = None
    if start:
        elapsed = max(0.0, ((end if end and end >= start else datetime.now()) - start).total_seconds())
    info.update({
        'document_id': doc.id,
        'document_title': doc.title,
        'uploaded_at': doc.uploaded_at.isoformat() if doc.uploaded_at else None,
        'question_count': n_questions,
        'has_questions': n_questions > 0,
        'elapsed_seconds': round(elapsed, 1) if elapsed is not None else None,
        'total_pages': doc.total_pages,
        'processed_pages': doc.processed_pages,
        'extraction_status': doc.extraction_status,
        'extraction_message': doc.extraction_message,
        'extraction_progress': doc.extraction_progress,
    })
    return jsonify(info)


# Route used by the polling JS in extraction_status.html  (/questions/<id>/status)
@app.route('/questions/<int:document_id>/status')
@require_login
def get_question_document_status(document_id):
    return _doc_status_response(document_id)


# Route used by extraction_status.js (/api/questions/<id>/status)
@app.route('/api/questions/<int:document_id>/status')
@require_login
def api_get_question_document_status(document_id):
    return _doc_status_response(document_id)


@app.route('/questions/<int:document_id>/extraction-status')
@require_login
def question_extraction_status(document_id):
    doc = QuestionDocument.query.get_or_404(document_id)
    if not current_user.is_admin and doc.uploader_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('question_documents'))
    return render_template('questions/extraction_status.html',
                           document_id=document_id, document=doc)


@app.route('/questions/<int:document_id>')
@require_login
def question_document_detail(document_id):
    document = QuestionDocument.query.get_or_404(document_id)
    questions = (Question.query
                 .filter_by(document_id=document_id)
                 .order_by(Question.id)
                 .all())
    units = (Unit.query.filter_by(subject_id=document.subject_id)
             .order_by(Unit.order_index).all())
    topics = Topic.query.filter(Topic.unit_id.in_([u.id for u in units])).all() if units else []
    uncategorised = sum(1 for q in questions if not q.unit_id)
    return render_template('questions/detail.html', document=document, questions=questions,
                           units=units, topics=topics, uncategorised=uncategorised,
                           subjects=Subject.query.order_by(Subject.name).all(),
                           can_edit=_can_edit_document(document))


@app.route('/questions/<int:document_id>/reextract', methods=['POST'])
@require_login
def reextract_question_document(document_id):
    """Throw away this document's questions and run extraction again."""
    doc = QuestionDocument.query.get_or_404(document_id)
    if not _can_edit_document(doc) or not _csrf_ok():
        flash('Not allowed.', 'error')
        return redirect(url_for('question_document_detail', document_id=document_id))
    if doc.extraction_status in (QuestionDocument.STATUS_PROCESSING,
                                 QuestionDocument.STATUS_EXTRACTING,
                                 QuestionDocument.STATUS_SAVING):
        flash('Extraction is already running.', 'warning')
        return redirect(url_for('question_extraction_status', document_id=document_id))
    doc.extraction_started_at = None
    doc.update_status(QuestionDocument.STATUS_PENDING, 'Queued for re-extraction…', 0)
    _start_extraction(doc.id, replace_existing=True)
    flash('Re-extraction started.', 'info')
    return redirect(url_for('question_extraction_status', document_id=document_id))


@app.route('/questions/<int:document_id>/recategorize', methods=['POST'])
@require_login
def recategorize_question_document(document_id):
    """Re-run unit/topic matching (e.g. after adding units). Keeps manual choices."""
    doc = QuestionDocument.query.get_or_404(document_id)
    if not _can_edit_document(doc) or not _csrf_ok():
        flash('Not allowed.', 'error')
        return redirect(url_for('question_document_detail', document_id=document_id))
    result = QuestionExtractor().recategorise(doc.subject_id, list(doc.questions))
    if result is None:
        flash(f'"{doc.subject.name}" has no units yet. Add units (and topics) for this subject first.',
              'warning')
    else:
        db.session.commit()
        assigned, considered = result
        flash(f'Re-categorised {considered} questions: {assigned} matched a unit. '
              f'Questions you assigned by hand were left unchanged.', 'success')
    return redirect(url_for('question_document_detail', document_id=document_id))


@app.route('/questions/<int:document_id>/move', methods=['POST'])
@require_login
def move_question_document(document_id):
    """File the document and its questions under a different subject."""
    doc = QuestionDocument.query.get_or_404(document_id)
    if not _can_edit_document(doc) or not _csrf_ok():
        flash('Not allowed.', 'error')
        return redirect(url_for('question_document_detail', document_id=document_id))
    new_subject = db.session.get(Subject, request.form.get('subject_id', type=int) or 0)
    if not new_subject:
        flash('Choose a subject.', 'error')
    elif new_subject.id == doc.subject_id:
        flash(f'The document is already filed under {new_subject.name}.', 'info')
    else:
        try:
            assigned, total = QuestionExtractor().move_document(doc, new_subject.id)
            db.session.commit()
            flash(f'Moved to {new_subject.name}. {assigned} of {total} questions matched a unit.'
                  + ('' if new_subject.units else ' This subject has no units yet.'), 'success')
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Move document {document_id} failed: {e}", exc_info=True)
            flash(f'Could not move the document: {e}', 'error')
    return redirect(url_for('question_document_detail', document_id=document_id))


@app.route('/questions/<int:document_id>/delete', methods=['POST'])
@require_login
def delete_question_document(document_id):
    doc = QuestionDocument.query.get_or_404(document_id)
    if not _can_edit_document(doc) or not _csrf_ok():
        flash('Not allowed.', 'error')
        return redirect(url_for('question_document_detail', document_id=document_id))
    path = doc.file_path
    fig_dir = QuestionExtractor.figure_dir(doc.id)
    db.session.delete(doc)          # cascades to its questions
    db.session.commit()
    try:
        if path and os.path.exists(path):
            os.remove(path)
        if os.path.isdir(fig_dir):
            import shutil
            shutil.rmtree(fig_dir, ignore_errors=True)
    except OSError:
        pass
    flash('Document and its questions deleted.', 'success')
    return redirect(url_for('question_documents'))


@app.template_filter('figure_count')
def _figure_count(raw):
    from question_processor import _image_list
    return len(_image_list(raw))


@app.route('/questions/figure/<int:question_id>/<int:index>')
@require_login
def question_figure(question_id, index):
    """Serve a figure cropped from the paper (only files inside the upload folder)."""
    from question_processor import _image_list
    q = Question.query.get_or_404(question_id)
    paths = _image_list(q.image_paths)
    if index >= len(paths):
        abort(404)
    root = os.path.realpath(app.config['UPLOAD_FOLDER'])
    path = os.path.realpath(paths[index])
    if not path.startswith(root + os.sep) or not os.path.isfile(path):
        abort(404)
    return send_file(path, mimetype='image/png', max_age=3600)


@app.route('/api/questions/<int:question_id>/assign', methods=['POST'])
@require_login
def api_assign_question(question_id):
    """Manually set a question's unit / topic / marks / difficulty (JSON)."""
    q = Question.query.get_or_404(question_id)
    if q.document and not _can_edit_document(q.document) or (not q.document and not current_user.is_admin):
        return jsonify({'error': 'Forbidden'}), 403
    if not _csrf_ok():
        return jsonify({'error': 'Invalid CSRF token'}), 400
    data = request.get_json(silent=True) or {}
    subject_id = q.document.subject_id if q.document else (q.unit.subject_id if q.unit else None)

    if 'unit_id' in data:
        unit = db.session.get(Unit, int(data['unit_id'])) if data['unit_id'] else None
        if unit and subject_id and unit.subject_id != subject_id:
            return jsonify({'error': 'Unit belongs to another subject'}), 400
        q.unit_id = unit.id if unit else None
        q.unit_confidence = 1.0 if unit else 0.0     # 1.0 = set by a person
        if not unit or (q.topic and q.topic.unit_id != unit.id):
            q.topic_id, q.topic_confidence = None, 0.0
    if 'topic_id' in data:
        topic = db.session.get(Topic, int(data['topic_id'])) if data['topic_id'] else None
        if topic and q.unit_id and topic.unit_id != q.unit_id:
            return jsonify({'error': 'Topic is not in the selected unit'}), 400
        q.topic_id = topic.id if topic else None
        q.topic_confidence = 1.0 if topic else 0.0
        if topic:
            q.unit_id, q.unit_confidence = topic.unit_id, 1.0
    if 'marks' in data:
        try:
            marks = int(data['marks'])
        except (TypeError, ValueError):
            return jsonify({'error': 'Marks must be a number'}), 400
        if not 1 <= marks <= 100:
            return jsonify({'error': 'Marks must be between 1 and 100'}), 400
        q.marks = marks
    if data.get('difficulty_level') in ('easy', 'medium', 'hard'):
        q.difficulty_level = data['difficulty_level']
    db.session.commit()
    return jsonify({'ok': True, 'unit_id': q.unit_id, 'topic_id': q.topic_id,
                    'marks': q.marks, 'difficulty_level': q.difficulty_level})


@app.route('/questions/<int:document_id>/download')
@require_login
def download_question_document(document_id):
    document = QuestionDocument.query.get_or_404(document_id)
    try:
        return send_file(document.file_path, as_attachment=True,
                         download_name=document.original_filename,
                         mimetype='application/pdf')
    except FileNotFoundError:
        flash('File not found.', 'error')
        return redirect(url_for('question_document_detail', document_id=document_id))


# ---------------------------------------------------------------------------
# Paper generation
# ---------------------------------------------------------------------------
@app.route('/generate-paper', methods=['GET', 'POST'])
@require_login
def generate_question_paper():
    form = GenerateQuestionPaperForm()
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    is_preview = is_ajax and request.form.get('preview') == 'true'

    if request.method == 'GET':
        # units/topics are loaded by JS once a subject is picked
        form.unit_ids.choices, form.topic_ids.choices = [], []
    elif form.subject_id.data:
        # restrict unit/topic choices to the chosen subject
        units = Unit.query.filter_by(subject_id=form.subject_id.data).all()
        form.unit_ids.choices = [(u.id, u.name) for u in units]
        form.topic_ids.choices = [(t.id, t.name) for t in
                                  Topic.query.filter(Topic.unit_id.in_([u.id for u in units])).all()]

    if form.validate_on_submit():
        extractor = QuestionExtractor()
        dist = {
            'easy': form.easy_percentage.data / 100.0,
            'medium': form.medium_percentage.data / 100.0,
            'hard': form.hard_percentage.data / 100.0,
        }
        unit_ids = form.unit_ids.data or None
        topic_ids = form.topic_ids.data or None
        previewed = [int(i) for i in (form.question_ids.data or '').split(',') if i.strip().isdigit()]

        if is_preview:
            try:
                questions, info = extractor.select_questions(
                    form.subject_id.data, unit_ids, topic_ids,
                    form.total_marks.data, dist)
                if not questions:
                    return jsonify({'error': _no_questions_message(form.subject_id.data, unit_ids),
                                    'info': info}), 422
                from question_processor import paper_layout, duration_text
                sel_units = (Unit.query.filter(Unit.id.in_(unit_ids)).order_by(Unit.order_index).all()
                             if unit_ids else [])
                html = render_template(
                    'questions/paper_preview.html',
                    title=form.title.data, subject=db.session.get(Subject, form.subject_id.data),
                    units=sel_units or None,
                    layout=paper_layout(questions, by_unit=len(sel_units) > 1),
                    duration_label=duration_text(form.duration_minutes.data or 180),
                    questions=questions, total_marks=info['selected_marks'],
                    duration_minutes=form.duration_minutes.data,
                    difficulty_distribution=dist, info=info, now=datetime.now())
                return jsonify({'preview_html': html, 'question_ids': info['question_ids'],
                                'warnings': info['warnings'], 'info': info})
            except Exception as e:
                current_app.logger.exception('Preview error')
                return jsonify({'error': str(e)}), 500

        try:
            result = extractor.generate_question_paper(
                subject_id=form.subject_id.data, unit_ids=unit_ids, topic_ids=topic_ids,
                total_marks=form.total_marks.data, difficulty_distribution=dist,
                title=form.title.data, duration_minutes=form.duration_minutes.data,
                question_ids=previewed or None)
            if result:
                filename, file_path, info = result
                paper = GeneratedQuestionPaper(
                    title=form.title.data,
                    subject_id=form.subject_id.data,
                    unit_ids=json.dumps(unit_ids) if unit_ids else None,
                    topic_ids=json.dumps(topic_ids) if topic_ids else None,
                    total_marks=info['selected_marks'],
                    duration_minutes=form.duration_minutes.data,
                    filename=filename, file_path=file_path,
                    generated_by=current_user.id,
                )
                db.session.add(paper)
                db.session.commit()
                for w in info['warnings']:
                    flash(w, 'warning')
                flash(f'Question paper generated: {len(info["question_ids"])} questions, '
                      f'{info["selected_marks"]} marks.', 'success')
                return redirect(url_for('my_generated_papers', new=paper.id))
            flash(_no_questions_message(form.subject_id.data, unit_ids), 'error')
        except Exception as e:
            current_app.logger.exception('Paper generation error')
            flash(f'Error generating paper: {e}', 'error')
    elif request.method == 'POST' and is_ajax:
        errors = {f: errs for f, errs in form.errors.items()}
        msg = '; '.join(f"{getattr(form, f).label.text}: {e[0]}" for f, e in errors.items()
                        if hasattr(form, f)) or 'Invalid request'
        return jsonify({'error': msg, 'errors': errors}), 400

    return render_template('questions/generate.html', form=form)


def _no_questions_message(subject_id, unit_ids):
    subject = db.session.get(Subject, subject_id)
    name = subject.name if subject else 'this subject'
    total = (Question.query.outerjoin(Unit, Question.unit_id == Unit.id)
             .outerjoin(QuestionDocument, Question.document_id == QuestionDocument.id)
             .filter(db.or_(Unit.subject_id == subject_id,
                            QuestionDocument.subject_id == subject_id)).count())
    if total == 0:
        return f'There are no questions for {name} yet. Upload a question paper for this subject first.'
    if unit_ids:
        unassigned = (Question.query.join(QuestionDocument)
                      .filter(QuestionDocument.subject_id == subject_id,
                              Question.unit_id.is_(None)).count())
        hint = (f' {unassigned} questions for {name} are not assigned to any unit — open the '
                f'question document and use "Re-categorise" or assign units by hand.'
                if unassigned else '')
        return f'No questions are assigned to the selected units.{hint}'
    return 'No questions matched your criteria.'


@app.route('/generated-papers/<int:id>/download')
@require_login
def download_generated_paper(id):
    paper = GeneratedQuestionPaper.query.get_or_404(id)
    paper.download_count += 1
    db.session.commit()
    try:
        return send_file(paper.file_path, as_attachment=True,
                         download_name=f"{paper.title}.pdf",
                         mimetype='application/pdf')
    except FileNotFoundError:
        flash('File not found.', 'error')
        return redirect(url_for('my_generated_papers'))


@app.route('/generated-papers/<int:id>/delete', methods=['POST'])
@require_login
def delete_generated_paper(id):
    paper = GeneratedQuestionPaper.query.get_or_404(id)
    if not (current_user.is_admin or paper.generated_by == current_user.id) or not _csrf_ok():
        flash('Not allowed.', 'error')
        return redirect(url_for('my_generated_papers'))
    path, title = paper.file_path, paper.title
    db.session.delete(paper)
    db.session.commit()
    root = os.path.realpath(app.config['UPLOAD_FOLDER'])
    try:
        if path and os.path.realpath(path).startswith(root + os.sep) and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass
    flash(f'Deleted "{title}".', 'success')
    return redirect(url_for('my_generated_papers'))


@app.route('/my-generated-papers')
@require_login
def my_generated_papers():
    papers = (GeneratedQuestionPaper.query
              .filter_by(generated_by=current_user.id)
              .order_by(desc(GeneratedQuestionPaper.generated_at)).all())
    unit_names = {u.id: u.name for u in Unit.query.all()}
    return render_template('questions/my_generated.html', papers=papers, unit_names=unit_names)


# ---------------------------------------------------------------------------
# Subject / Unit / Topic admin
# ---------------------------------------------------------------------------
@app.route('/admin/subjects')
@require_admin
def manage_subjects():
    return render_template('admin/subjects.html',
                           subjects=Subject.query.order_by(Subject.name).all(),
                           form=SubjectManagementForm())


@app.route('/admin/subjects/add', methods=['POST'])
@require_admin
def add_subject():
    form = SubjectManagementForm()
    if form.validate_on_submit():
        if Subject.query.filter_by(code=form.code.data).first():
            flash('Subject code already exists.', 'error')
        else:
            db.session.add(Subject(name=form.name.data, code=form.code.data,
                                   department_id=form.department_id.data))
            db.session.commit()
            flash('Subject added!', 'success')
    return redirect(url_for('manage_subjects'))


def _flash_form_errors(form):
    for field, errs in form.errors.items():
        label = getattr(form, field).label.text if hasattr(form, field) else field
        flash(f'{label}: {errs[0]}', 'error')


@app.route('/admin/units')
@require_admin
def manage_units():
    subjects = Subject.query.order_by(Subject.name).all()
    q_counts = dict(db.session.query(Question.unit_id, func.count(Question.id))
                    .filter(Question.unit_id.isnot(None)).group_by(Question.unit_id).all())
    form = UnitManagementForm()
    if request.args.get('subject_id', type=int):
        form.subject_id.data = request.args.get('subject_id', type=int)
    return render_template('admin/units.html', subjects=subjects, q_counts=q_counts, form=form)


@app.route('/admin/units/add', methods=['POST'])
@require_admin
def add_unit():
    form = UnitManagementForm()
    if form.validate_on_submit():
        db.session.add(Unit(name=form.name.data.strip(), description=form.description.data,
                            subject_id=form.subject_id.data, order_index=form.order_index.data))
        db.session.commit()
        flash(f'Unit "{form.name.data}" added. Re-categorise this subject\'s documents to use it.',
              'success')
    else:
        _flash_form_errors(form)
    return redirect(url_for('manage_units', subject_id=form.subject_id.data))


@app.route('/admin/units/<int:unit_id>/edit', methods=['POST'])
@require_admin
def edit_unit(unit_id):
    unit = Unit.query.get_or_404(unit_id)
    if not _csrf_ok():
        flash('Invalid form submission.', 'error')
    elif not (request.form.get('name') or '').strip():
        flash('Unit name is required.', 'error')
    else:
        unit.name = request.form['name'].strip()[:100]
        unit.description = request.form.get('description', '').strip()
        unit.order_index = request.form.get('order_index', type=int) or unit.order_index
        db.session.commit()
        flash(f'Unit "{unit.name}" updated.', 'success')
    return redirect(url_for('manage_units', subject_id=unit.subject_id) + f'#unit-{unit.id}')


@app.route('/admin/units/<int:unit_id>/delete', methods=['POST'])
@require_admin
def delete_unit(unit_id):
    unit = Unit.query.get_or_404(unit_id)
    if not _csrf_ok():
        flash('Invalid form submission.', 'error')
        return redirect(url_for('manage_units'))
    topic_ids = [t.id for t in unit.topics]
    # questions stay in the bank, just uncategorised
    Question.query.filter(db.or_(Question.unit_id == unit.id,
                                 Question.topic_id.in_(topic_ids) if topic_ids else False)) \
        .update({'unit_id': None, 'topic_id': None, 'unit_confidence': 0.0,
                 'topic_confidence': 0.0}, synchronize_session=False)
    subject_id, name = unit.subject_id, unit.name
    db.session.delete(unit)     # cascades to topics
    db.session.commit()
    flash(f'Unit "{name}" and its topics deleted; its questions are now uncategorised.', 'success')
    return redirect(url_for('manage_units', subject_id=subject_id))


@app.route('/admin/topics')
@require_admin
def manage_topics():
    subjects = Subject.query.order_by(Subject.name).all()
    q_counts = dict(db.session.query(Question.topic_id, func.count(Question.id))
                    .filter(Question.topic_id.isnot(None)).group_by(Question.topic_id).all())
    form = TopicManagementForm()
    if request.args.get('unit_id', type=int):
        form.unit_id.data = request.args.get('unit_id', type=int)
    return render_template('admin/topics.html', subjects=subjects, q_counts=q_counts, form=form)


@app.route('/admin/topics/add', methods=['POST'])
@require_admin
def add_topic():
    form = TopicManagementForm()
    if form.validate_on_submit():
        db.session.add(Topic(name=form.name.data.strip(), description=form.description.data,
                             unit_id=form.unit_id.data, difficulty_level=form.difficulty_level.data))
        db.session.commit()
        flash(f'Topic "{form.name.data}" added.', 'success')
    else:
        _flash_form_errors(form)
    return redirect(url_for('manage_topics', unit_id=form.unit_id.data))


@app.route('/admin/topics/<int:topic_id>/edit', methods=['POST'])
@require_admin
def edit_topic(topic_id):
    topic = Topic.query.get_or_404(topic_id)
    if not _csrf_ok():
        flash('Invalid form submission.', 'error')
    elif not (request.form.get('name') or '').strip():
        flash('Topic name is required.', 'error')
    else:
        topic.name = request.form['name'].strip()[:100]
        topic.description = request.form.get('description', '').strip()
        db.session.commit()
        flash(f'Topic "{topic.name}" updated.', 'success')
    return redirect(url_for('manage_topics') + f'#topic-{topic.id}')


@app.route('/admin/topics/<int:topic_id>/delete', methods=['POST'])
@require_admin
def delete_topic(topic_id):
    topic = Topic.query.get_or_404(topic_id)
    if not _csrf_ok():
        flash('Invalid form submission.', 'error')
        return redirect(url_for('manage_topics'))
    Question.query.filter_by(topic_id=topic.id).update(
        {'topic_id': None, 'topic_confidence': 0.0}, synchronize_session=False)
    name = topic.name
    db.session.delete(topic)
    db.session.commit()
    flash(f'Topic "{name}" deleted; its questions keep their unit.', 'success')
    return redirect(url_for('manage_topics'))


# ---------------------------------------------------------------------------
# Question CRUD
# ---------------------------------------------------------------------------
@app.route('/manage/questions')
@require_login
@require_admin
def manage_questions():
    page = request.args.get('page', 1, type=int)
    subject_id = request.args.get('subject_id', type=int)
    unit_id = request.args.get('unit_id', type=int)
    topic_id = request.args.get('topic_id', type=int)
    difficulty = request.args.get('difficulty')
    search = request.args.get('search', '').strip()

    q = Question.query
    if subject_id:
        q = (q.outerjoin(Unit, Question.unit_id == Unit.id)
             .outerjoin(QuestionDocument, Question.document_id == QuestionDocument.id)
             .filter(db.or_(Unit.subject_id == subject_id,
                            QuestionDocument.subject_id == subject_id)))
    if request.args.get('uncategorised'):
        q = q.filter(Question.unit_id.is_(None))
    if unit_id:
        q = q.filter(Question.unit_id == unit_id)
    if topic_id:
        q = q.filter(Question.topic_id == topic_id)
    if difficulty:
        q = q.filter(Question.difficulty_level == difficulty)
    if search:
        q = q.filter(db.or_(Question.question_text.ilike(f"%{search}%"),
                             Question.figure_text.ilike(f"%{search}%")))

    questions = q.order_by(Question.created_at.desc()).paginate(page=page, per_page=20)
    subjects = Subject.query.all()
    units = Unit.query.filter_by(subject_id=subject_id).all() if subject_id else Unit.query.all()
    topics = Topic.query.filter_by(unit_id=unit_id).all() if unit_id else Topic.query.all()

    return render_template('manage_questions.html',
                           questions=questions, subjects=subjects,
                           units=units, topics=topics,
                           current_filters={
                               'subject_id': subject_id, 'unit_id': unit_id,
                               'topic_id': topic_id, 'difficulty': difficulty,
                               'search': search,
                           })


@app.route('/questions/add', methods=['GET', 'POST'])
@require_login
@require_admin
def add_question():
    form = ManualQuestionForm()
    if form.validate_on_submit():
        try:
            q = Question(
                question_text=form.question_text.data,
                question_type=form.question_type.data,
                difficulty_level=form.difficulty_level.data,
                marks=form.marks.data,
                unit_id=form.unit_id.data or None,
                topic_id=form.topic_id.data if form.topic_id.data and form.topic_id.data != 0 else None,
                has_formula=form.has_formula.data,
                has_image=form.has_image.data,
                image_paths=form.image_path.data if form.has_image.data and form.image_path.data else None,
                # document_id is nullable — leave as None for manual questions
                document_id=form.document_id.data if form.document_id.data and form.document_id.data != 0 else None,
                page_number=form.page_number.data or None,
                question_number=form.question_number.data or None,
                unit_confidence=1.0 if form.unit_id.data else 0.0,
                topic_confidence=1.0 if form.topic_id.data else 0.0,
            )
            db.session.add(q)
            db.session.commit()
            flash('Question added!', 'success')
            return redirect(url_for('manage_questions'))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Error adding question: {e}")
            flash('An error occurred. Please try again.', 'error')
    return render_template('add_question.html', form=form)


@app.route('/questions/<int:question_id>/edit', methods=['GET', 'POST'])
@require_login
@require_admin
def edit_question(question_id):
    question = Question.query.get_or_404(question_id)
    form = ManualQuestionForm(obj=question)
    if request.method == 'GET':
        form.subject_id.data = (question.unit.subject_id if question.unit else
                                question.document.subject_id if question.document else 0)
        form.topic_id.data = question.topic_id or 0
        form.document_id.data = question.document_id or 0
    if form.validate_on_submit():
        old_unit, old_topic = question.unit_id, question.topic_id
        try:
            question.question_text = form.question_text.data
            question.question_type = form.question_type.data
            question.difficulty_level = form.difficulty_level.data
            question.marks = form.marks.data
            question.unit_id = form.unit_id.data or None
            question.topic_id = form.topic_id.data if form.topic_id.data and form.topic_id.data != 0 else None
            question.has_formula = form.has_formula.data
            question.has_image = form.has_image.data
            question.image_paths = form.image_path.data if form.has_image.data and form.image_path.data else None
            question.document_id = form.document_id.data if form.document_id.data and form.document_id.data != 0 else None
            question.page_number = form.page_number.data or None
            question.question_number = form.question_number.data or None
            if question.unit_id != old_unit or question.topic_id != old_topic:
                question.unit_confidence = 1.0 if question.unit_id else 0.0
                question.topic_confidence = 1.0 if question.topic_id else 0.0
            db.session.commit()
            flash('Question updated!', 'success')
            return redirect(url_for('manage_questions'))
        except Exception as e:
            db.session.rollback()
            app.logger.error(f"Error updating question: {e}")
            flash('An error occurred. Please try again.', 'error')
    return render_template('edit_question.html', form=form, question=question)


@app.route('/questions/<int:question_id>/delete', methods=['POST'])
@require_login
@require_admin
def delete_question(question_id):
    question = Question.query.get_or_404(question_id)
    if not _csrf_ok():
        flash('Your session expired — please try again.', 'error')
        return redirect(url_for('manage_questions'))
    try:
        db.session.delete(question)
        db.session.commit()
        flash('Question deleted!', 'success')
    except Exception as e:
        db.session.rollback()
        flash('Error deleting question.', 'error')
    return redirect(url_for('manage_questions'))


# ---------------------------------------------------------------------------
# API helpers for dynamic dropdowns
# ---------------------------------------------------------------------------
@app.route('/api/units/<int:subject_id>')
def api_get_units(subject_id):
    units = Unit.query.filter_by(subject_id=subject_id).all()
    return jsonify([{'id': u.id, 'name': u.name} for u in units])


@app.route('/api/topics/<int:unit_id>')
def api_get_topics(unit_id):
    topics = Topic.query.filter_by(unit_id=unit_id).all()
    return jsonify([{'id': t.id, 'name': t.name} for t in topics])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _save_question_document_file(file, subject, academic_year):
    """Save PDF to uploads/questions/<subject_code>/<year>/"""
    if not (file and file.filename.lower().endswith('.pdf')):
        return None, None
    filename = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secure_filename(file.filename)}"
    base = os.path.abspath(current_app.config.get('UPLOAD_FOLDER', 'uploads'))
    year_str = str(academic_year or datetime.now().year)
    dest = os.path.join(base, 'questions', secure_filename(subject.code), year_str)
    os.makedirs(dest, exist_ok=True)
    file_path = os.path.join(dest, filename)
    try:
        file.save(file_path)
        return filename, file_path
    except Exception as e:
        app.logger.error(f"File save error: {e}")
        return None, None
