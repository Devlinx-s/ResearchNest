"""
Permission tests: every important route x every kind of user.

    venv/bin/python -m unittest tests.test_permissions -v

Runs on a throw-away database and upload folder (never the real ones).
"""
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix='rn-perm-')
os.environ['RESEARCHNEST_DATABASE_URI'] = 'sqlite:///' + os.path.join(TMP, 'test.db')
os.environ['RESEARCHNEST_UPLOAD_FOLDER'] = os.path.join(TMP, 'uploads')
os.environ['SECRET_KEY'] = 'test-only-secret'
os.environ.pop('RESEARCHNEST_SAMPLE_DATA', None)
sys.path.insert(0, ROOT)

from app import app, db  # noqa: E402
import routes  # noqa: E402
from models import (AcademicYear, AuditLog, Department, Enrollment, GeneratedQuestionPaper,  # noqa: E402
                    PaperAssignment, Question, QuestionDocument, SchoolClass, Subject,
                    TeachingAssignment, Unit, User)

PW = 'Passw0rd!x'

from flask import g  # noqa: E402
from flask.testing import FlaskClient  # noqa: E402


class IsolatedClient(FlaskClient):
    """The tests keep an app context pushed for DB access; requests would then share
    its `g` (logged-in user, cached CSRF token). Clear it around every request."""
    def open(self, *args, **kwargs):
        for k in list(vars(g)):
            g.pop(k, None)
        try:
            return super().open(*args, **kwargs)
        finally:
            for k in list(vars(g)):
                g.pop(k, None)
            db.session.expire_all()


app.test_client_class = IsolatedClient


def _pdf(path, text='Past paper'):
    """A tiny real PDF so downloads work."""
    import fitz
    os.makedirs(os.path.dirname(path), exist_ok=True)
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), text)
    doc.save(path)


class Fixture:
    """School with two classes, two subjects, two teachers, students."""

    @classmethod
    def build(cls):
        f = cls()
        dept = Department.query.first()
        f.year = AcademicYear.query.filter_by(is_current=True).first() or AcademicYear(name='2026', is_current=True)
        db.session.add(f.year)
        f.math = Subject(name='Mathematics', code='MAT', department_id=dept.id)
        f.chem = Subject(name='Chemistry', code='CHE', department_id=dept.id)
        db.session.add_all([f.math, f.chem])
        db.session.flush()
        f.class_a = SchoolClass(name='Form 2 East', level='Form 2', academic_year_id=f.year.id, join_code='JOINAAAA')
        f.class_b = SchoolClass(name='Form 2 West', level='Form 2', academic_year_id=f.year.id, join_code='JOINBBBB')
        db.session.add_all([f.class_a, f.class_b])

        def user(email, role, status='active'):
            u = User(email=email, first_name=email.split('@')[0].title(), last_name='Test', status=status)
            u.set_role(role)
            u.set_password(PW)
            db.session.add(u)
            return u
        f.admin = user('admin@school.test', 'admin')
        f.t_math = user('tmath@school.test', 'teacher')       # teaches MAT to class A
        f.t_chem = user('tchem@school.test', 'teacher')       # teaches CHE to class B
        f.t_none = user('tnone@school.test', 'teacher')       # no assignments
        f.s_a = user('sa@school.test', 'student')             # class A
        f.s_b = user('sb@school.test', 'student')             # class B
        f.s_pending = user('sp@school.test', 'student', 'pending')   # class A, not approved
        f.s_disabled = user('sd@school.test', 'student', 'disabled')
        db.session.flush()
        db.session.add_all([
            TeachingAssignment(teacher_id=f.t_math.id, class_id=f.class_a.id, subject_id=f.math.id),
            TeachingAssignment(teacher_id=f.t_chem.id, class_id=f.class_b.id, subject_id=f.chem.id),
            Enrollment(student_id=f.s_a.id, class_id=f.class_a.id),
            Enrollment(student_id=f.s_b.id, class_id=f.class_b.id),
            Enrollment(student_id=f.s_pending.id, class_id=f.class_a.id),
            Enrollment(student_id=f.s_disabled.id, class_id=f.class_a.id),
        ])
        f.unit = Unit(name='Algebra', subject_id=f.math.id, order_index=1)
        f.chem_unit = Unit(name='Acids', subject_id=f.chem.id, order_index=1)
        db.session.add_all([f.unit, f.chem_unit])
        db.session.flush()

        up = app.config['UPLOAD_FOLDER']
        def doc(subject, title, library, uploader):
            path = os.path.join(up, 'questions', subject.code, f'{title}.pdf')
            _pdf(path, title)
            d = QuestionDocument(title=title, filename=f'{title}.pdf', original_filename=f'{title}.pdf',
                                 file_path=path, file_size=os.path.getsize(path), subject_id=subject.id,
                                 uploader_id=uploader.id, extraction_status='completed',
                                 library_visible=library)
            db.session.add(d)
            db.session.flush()
            return d
        f.doc_math_lib = doc(f.math, 'MathPublic', True, f.t_math)
        f.doc_math_priv = doc(f.math, 'MathPrivate', False, f.t_math)
        f.doc_chem_lib = doc(f.chem, 'ChemPublic', True, f.t_chem)

        def question(d, n, text, marks, vis, unit):
            q = Question(question_text=text, question_number=str(n), marks=marks, document_id=d.id,
                         unit_id=unit.id, difficulty_level='medium', visibility=vis, page_number=1,
                         question_type='short_answer')
            db.session.add(q)
            return q
        f.q_exam = [question(f.doc_math_priv, i, f'Solve exam equation number {i} for x.', 5, 'exam', f.unit)
                    for i in range(1, 5)]
        f.q_practice = [question(f.doc_math_lib, i, f'Factorise practice expression number {i}.', 5,
                                 'practice', f.unit) for i in range(1, 5)]
        f.q_chem = question(f.doc_chem_lib, 1, 'Name an acid used in batteries.', 4, 'practice', f.chem_unit)
        db.session.flush()

        # a figure for a math exam question
        fig = os.path.join(up, 'question_figures', str(f.doc_math_priv.id), 'f.png')
        os.makedirs(os.path.dirname(fig), exist_ok=True)
        import fitz
        fitz.open().new_page().get_pixmap().save(fig)
        f.q_exam[0].image_paths = json.dumps([fig])

        def paper(owner, subject, kind='exam'):
            path = os.path.join(up, 'question_papers', f'{owner.id}-{kind}-{subject.code}.pdf')
            _pdf(path, 'Generated')
            p = GeneratedQuestionPaper(title=f'{subject.name} {kind}', subject_id=subject.id, filename='x.pdf',
                                       file_path=path, generated_by=owner.id, kind=kind, total_marks=20)
            db.session.add(p)
            db.session.flush()
            return p
        f.paper_released = paper(f.t_math, f.math)
        f.paper_future = paper(f.t_math, f.math, 'revision')
        f.paper_private = paper(f.t_math, f.math)
        f.paper_chem = paper(f.t_chem, f.chem)
        f.practice_sb = paper(f.s_b, f.chem, 'practice')
        now = datetime.now()
        f.pa_released = PaperAssignment(paper_id=f.paper_released.id, class_id=f.class_a.id,
                                        release_at=now - timedelta(hours=1), published_by=f.t_math.id)
        f.pa_future = PaperAssignment(paper_id=f.paper_future.id, class_id=f.class_a.id,
                                      release_at=now + timedelta(days=2), published_by=f.t_math.id)
        db.session.add_all([f.pa_released, f.pa_future])
        db.session.commit()
        return f


class PermissionTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        app.config.update(TESTING=True)
        cls.ctx = app.app_context()
        cls.ctx.push()
        cls.f = Fixture.build()
        routes._admin_exists = False
        # keep plain ids (objects detach between requests)
        f = cls.f
        cls.ids = {k: getattr(f, k).id for k in vars(f) if hasattr(getattr(f, k), 'id')}
        cls.ids['q_exam'] = [q.id for q in f.q_exam]
        cls.ids['q_practice'] = [q.id for q in f.q_practice]

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        cls.ctx.pop()
        shutil.rmtree(TMP, ignore_errors=True)

    # ------------------------------------------------------------------ helpers
    def client_for(self, who):
        c = app.test_client()
        if who is None:
            return c
        email = {'admin': 'admin@school.test', 't_math': 'tmath@school.test', 't_chem': 'tchem@school.test',
                 't_none': 'tnone@school.test', 's_a': 'sa@school.test', 's_b': 'sb@school.test'}[who]
        token = self.token(c, '/login')
        r = c.post('/login', data={'email': email, 'password': PW, 'csrf_token': token})
        self.assertEqual(r.status_code, 302, f'login failed for {who}')
        c.csrf = self.token(c, '/profile')
        return c

    @staticmethod
    def token(c, path):
        html = c.get(path).get_data(as_text=True)
        m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html) or \
            re.search(r'value="([^"]+)"[^>]*name="csrf_token"', html)
        assert m, f'no csrf token on {path}'
        return m.group(1)

    def post(self, c, path, data=None, **kw):
        data = dict(data or {})
        data.setdefault('csrf_token', getattr(c, 'csrf', ''))
        return c.post(path, data=data, **kw)

    def assertStatus(self, resp, expected, msg=''):
        self.assertIn(resp.status_code, expected if isinstance(expected, (list, tuple, set)) else [expected],
                      f'{msg} -> {resp.status_code}')

    # ------------------------------------------------------------------ matrix
    def test_get_matrix(self):
        """Who may open which page. 302 to login for anonymous; 403 role gate; 404 out of scope."""
        i = self.ids
        LOGIN = 302
        rows = [
            # path,                                      anon,  admin, t_math, t_chem, t_none, s_a, s_b
            ('/',                                        200,   200,   200,    200,    200,    302, 302),
            ('/student',                                 LOGIN, 403,   403,    403,    403,    200, 200),
            ('/student/papers',                          LOGIN, 403,   403,    403,    403,    200, 200),
            ('/student/practice',                        LOGIN, 403,   403,    403,    403,    200, 200),
            ('/library',                                 LOGIN, 200,   200,    200,    200,    200, 200),
            ('/admin/school',                            LOGIN, 200,   403,    403,    403,    403, 403),
            ('/admin/users',                             LOGIN, 200,   403,    403,    403,    403, 403),
            ('/admin/audit',                             LOGIN, 200,   403,    403,    403,    403, 403),
            ('/admin/subjects',                          LOGIN, 200,   403,    403,    403,    403, 403),
            ('/admin',                                   LOGIN, 200,   403,    403,    403,    403, 403),
            (f'/admin/classes/{i["class_a"]}/slip',      LOGIN, 200,   403,    403,    403,    403, 403),
            ('/classes',                                 LOGIN, 200,   200,    200,    200,    403, 403),
            (f'/classes/{i["class_a"]}',                 LOGIN, 200,   200,    404,    404,    403, 403),
            (f'/classes/{i["class_b"]}',                 LOGIN, 200,   404,    200,    404,    403, 403),
            ('/questions',                               LOGIN, 200,   200,    200,    200,    403, 403),
            ('/questions/upload',                        LOGIN, 200,   200,    200,    200,    403, 403),
            (f'/questions/{i["doc_math_priv"]}',         LOGIN, 200,   200,    404,    404,    403, 403),
            (f'/questions/{i["doc_chem_lib"]}',          LOGIN, 200,   404,    200,    404,    403, 403),
            (f'/questions/{i["doc_math_priv"]}/extraction-status', LOGIN, 200, 200, 404, 404, 403, 403),
            (f'/questions/{i["doc_math_priv"]}/status',  LOGIN, 200,   200,    404,    404,    403, 403),
            (f'/questions/{i["doc_math_priv"]}/download', LOGIN, 200,  200,    404,    404,    404, 404),
            (f'/questions/{i["doc_math_lib"]}/download', LOGIN, 200,   200,    404,    404,    200, 404),
            (f'/questions/{i["doc_chem_lib"]}/download', LOGIN, 200,   404,    200,    404,    404, 200),
            (f'/questions/figure/{i["q_exam"][0]}/0',    LOGIN, 200,   200,    404,    404,    404, 404),
            ('/manage/questions',                        LOGIN, 200,   200,    200,    200,    403, 403),
            (f'/questions/{i["q_exam"][0]}/edit',        LOGIN, 200,   200,    404,    404,    403, 403),
            ('/questions/add',                           LOGIN, 200,   200,    200,    200,    403, 403),
            ('/admin/units',                             LOGIN, 200,   200,    200,    200,    403, 403),
            ('/admin/topics',                            LOGIN, 200,   200,    200,    200,    403, 403),
            ('/generate-paper',                          LOGIN, 200,   200,    200,    200,    403, 403),
            ('/my-generated-papers',                     LOGIN, 200,   200,    200,    200,    403, 403),
            (f'/generated-papers/{i["paper_released"]}/download', LOGIN, 200, 200, 404, 404, 200, 404),
            (f'/generated-papers/{i["paper_future"]}/download',   LOGIN, 200, 200, 404, 404, 404, 404),
            (f'/generated-papers/{i["paper_private"]}/download',  LOGIN, 200, 200, 404, 404, 404, 404),
            (f'/generated-papers/{i["paper_chem"]}/download',     LOGIN, 200, 404, 200, 404, 404, 404),
            (f'/generated-papers/{i["practice_sb"]}/download',    LOGIN, 200, 404, 404, 404, 404, 200),
            ('/search',                                  LOGIN, 200,   200,    200,    200,    403, 403),
            ('/upload',                                  LOGIN, 200,   200,    200,    200,    403, 403),
            ('/my-papers',                               LOGIN, 200,   200,    200,    200,    403, 403),
            ('/setup',                                   404,   404,   404,    404,    404,    404, 404),
        ]
        who = [None, 'admin', 't_math', 't_chem', 't_none', 's_a', 's_b']
        clients = {w: self.client_for(w) for w in who}
        failures = []
        for path, *expect in rows:
            for w, exp in zip(who, expect):
                got = clients[w].get(path).status_code
                if got != exp:
                    failures.append(f'{path:55} {str(w):7} expected {exp} got {got}')
        self.assertFalse(failures, '\n' + '\n'.join(failures))

    def test_dropdown_apis_are_scoped(self):
        i = self.ids
        for who, subj, expect_any in [('t_math', i['math'], True), ('t_math', i['chem'], False),
                                      ('s_a', i['math'], True), ('s_a', i['chem'], False),
                                      ('s_b', i['chem'], True), ('admin', i['chem'], True)]:
            data = self.client_for(who).get(f'/api/units/{subj}').get_json()
            self.assertEqual(bool(data), expect_any, f'{who} units of {subj}')
        self.assertEqual(self.client_for(None).get(f'/api/units/{i["math"]}').status_code, 302)

    # ------------------------------------------------------------------ writes
    def test_csrf_required(self):
        c = self.client_for('t_math')
        r = c.post(f'/questions/{self.ids["doc_math_priv"]}/sharing', data={'library_visible': '1'})
        self.assertEqual(r.status_code, 400)
        r = c.post('/logout')
        self.assertEqual(r.status_code, 400)

    def test_logout_is_post_only(self):
        c = self.client_for('s_a')
        self.assertEqual(c.get('/logout').status_code, 405)
        self.assertStatus(self.post(c, '/logout'), 302)
        self.assertEqual(c.get('/student').status_code, 302)

    def test_question_edit_scope(self):
        i = self.ids
        qid = i['q_exam'][1]
        for who, exp in [('t_chem', 404), ('t_none', 404), ('s_a', 403)]:
            c = self.client_for(who)
            r = c.post(f'/api/questions/{qid}/assign', json={'marks': 9},
                       headers={'X-CSRFToken': getattr(c, 'csrf', '')})
            self.assertEqual(r.status_code, exp, who)
        c = self.client_for('t_math')
        r = c.post(f'/api/questions/{qid}/assign', json={'marks': 7, 'visibility': 'practice'},
                   headers={'X-CSRFToken': c.csrf})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(db.session.get(Question, qid).visibility, 'practice')
        r = c.post(f'/api/questions/{qid}/assign', json={'visibility': 'exam'}, headers={'X-CSRFToken': c.csrf})
        db.session.expire_all()
        self.assertEqual(db.session.get(Question, qid).visibility, 'exam')
        # cannot move a question into another subject's unit
        r = c.post(f'/api/questions/{qid}/assign', json={'unit_id': i['chem_unit']},
                   headers={'X-CSRFToken': c.csrf})
        self.assertEqual(r.status_code, 400)

    def test_document_actions_scope(self):
        i = self.ids
        doc = i['doc_math_priv']
        for path in [f'/questions/{doc}/delete', f'/questions/{doc}/move', f'/questions/{doc}/reextract',
                     f'/questions/{doc}/recategorize', f'/questions/{doc}/sharing']:
            self.assertEqual(self.post(self.client_for('t_chem'), path, {'subject_id': i['chem']}).status_code,
                             404, path)
            self.assertEqual(self.post(self.client_for('s_a'), path).status_code, 403, path)
        # teacher may not move their document into a subject they don't teach
        c = self.client_for('t_math')
        self.post(c, f'/questions/{doc}/move', {'subject_id': i['chem']})
        db.session.expire_all()
        self.assertEqual(db.session.get(QuestionDocument, doc).subject_id, i['math'])

    def test_upload_only_into_own_subject(self):
        import io
        c = self.client_for('t_math')
        r = self.post(c, '/questions/upload', {
            'subject_id': str(self.ids['chem']), 'title': 'x', 'document_type': 'question_paper',
            'academic_year': '2026', 'semester': '1',
            'file': (io.BytesIO(b'%PDF-1.4 test'), 'x.pdf')}, content_type='multipart/form-data')
        self.assertIn(r.status_code, (200, 404))     # rejected by choices or scope
        self.assertEqual(QuestionDocument.query.filter_by(title='x').count(), 0)

    def test_generate_scope(self):
        i = self.ids
        data = {'title': 'T', 'subject_id': str(i['chem']), 'total_marks': '10', 'duration_minutes': '60',
                'easy_percentage': '30', 'medium_percentage': '50', 'hard_percentage': '20', 'preview': 'true'}
        r = self.post(self.client_for('t_math'), '/generate-paper', data,
                      headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(r.status_code, 404)
        data['subject_id'] = str(i['math'])
        r = self.post(self.client_for('t_math'), '/generate-paper', data,
                      headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:300])

    def test_units_topics_scope(self):
        i = self.ids
        r = self.post(self.client_for('t_math'), f'/admin/units/{i["chem_unit"]}/edit', {'name': 'Hacked'})
        self.assertEqual(r.status_code, 404)
        r = self.post(self.client_for('t_math'), '/admin/units/add',
                      {'name': 'New', 'subject_id': str(i['chem']), 'order_index': '2'})
        self.assertEqual(Unit.query.filter_by(name='New').count(), 0)
        r = self.post(self.client_for('t_math'), f'/admin/units/{i["unit"]}/edit',
                      {'name': 'Algebra I', 'order_index': '1'})
        self.assertEqual(r.status_code, 302)
        db.session.expire_all()
        self.assertEqual(db.session.get(Unit, i['unit']).name, 'Algebra I')

    def test_publish_rules(self):
        i = self.ids
        # teacher can only publish own paper, to a class they teach that subject to
        self.assertEqual(self.post(self.client_for('t_math'), f'/generated-papers/{i["paper_private"]}/publish',
                                   {'class_id': str(i['class_b'])}).status_code, 404)
        self.assertEqual(self.post(self.client_for('t_chem'), f'/generated-papers/{i["paper_private"]}/publish',
                                   {'class_id': str(i['class_b'])}).status_code, 404)
        self.assertEqual(self.post(self.client_for('s_a'), f'/generated-papers/{i["paper_private"]}/publish',
                                   {'class_id': str(i['class_a'])}).status_code, 403)
        # practice papers can never be published
        self.assertEqual(self.post(self.client_for('admin'), f'/generated-papers/{i["practice_sb"]}/publish',
                                   {'class_id': str(i['class_b'])}).status_code, 404)
        c = self.client_for('t_math')
        release = (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M')
        r = self.post(c, f'/generated-papers/{i["paper_private"]}/publish',
                      {'class_id': str(i['class_a']), 'release_at': release})
        self.assertEqual(r.status_code, 302)
        # not yet visible to students
        self.assertEqual(self.client_for('s_a').get(f'/generated-papers/{i["paper_private"]}/download').status_code, 404)
        pa = PaperAssignment.query.filter_by(paper_id=i['paper_private']).one()
        pa.release_at = datetime.now() - timedelta(minutes=1)
        db.session.commit()
        self.assertEqual(self.client_for('s_a').get(f'/generated-papers/{i["paper_private"]}/download').status_code, 200)
        self.assertEqual(self.client_for('s_b').get(f'/generated-papers/{i["paper_private"]}/download').status_code, 404)
        # other teacher cannot withdraw it
        self.assertEqual(self.post(self.client_for('t_chem'), f'/paper-assignments/{pa.id}/unpublish').status_code, 404)
        self.assertEqual(self.post(c, f'/paper-assignments/{pa.id}/unpublish').status_code, 302)
        self.assertEqual(PaperAssignment.query.filter_by(paper_id=i['paper_private']).count(), 0)

    def test_delete_paper_rules(self):
        i = self.ids
        self.assertEqual(self.post(self.client_for('t_chem'), f'/generated-papers/{i["paper_released"]}/delete').status_code, 404)
        self.assertEqual(self.post(self.client_for('s_a'), f'/generated-papers/{i["paper_released"]}/delete').status_code, 404)
        self.assertEqual(self.post(self.client_for('s_a'), f'/generated-papers/{i["practice_sb"]}/delete').status_code, 404)

    def test_student_practice_uses_practice_questions_only(self):
        i = self.ids
        c = self.client_for('s_a')
        r = self.post(c, '/student/practice', {'subject_id': str(i['math']), 'total_marks': '10',
                                              'duration_minutes': '30'})
        self.assertEqual(r.status_code, 302)
        paper = (GeneratedQuestionPaper.query.filter_by(generated_by=i['s_a'], kind='practice')
                 .order_by(GeneratedQuestionPaper.id.desc()).first())
        self.assertIsNotNone(paper)
        used = set(json.loads(paper.question_ids))
        self.assertTrue(used)
        self.assertTrue(used <= set(i['q_practice']), 'practice paper used exam-only questions')
        # a subject the student does not take
        r = self.post(c, '/student/practice', {'subject_id': str(i['chem']), 'total_marks': '4'})
        self.assertEqual(r.status_code, 404)

    def test_practice_daily_limit(self):
        from models import AppSetting
        AppSetting.set('practice_daily_limit', 1)
        db.session.commit()
        try:
            c = self.client_for('s_b')
            before = GeneratedQuestionPaper.query.filter_by(generated_by=self.ids['s_b'], kind='practice').count()
            self.post(c, '/student/practice', {'subject_id': str(self.ids['chem']), 'total_marks': '4'})
            after = GeneratedQuestionPaper.query.filter_by(generated_by=self.ids['s_b'], kind='practice').count()
            # practice_sb fixture already counts for today, so the limit of 1 blocks this one
            self.assertEqual(before, after)
        finally:
            AppSetting.set('practice_daily_limit', 20)
            db.session.commit()

    def test_admin_only_writes(self):
        i = self.ids
        for who in ('t_math', 's_a'):
            c = self.client_for(who)
            for path, data in [('/admin/classes', {'name': 'X'}), ('/admin/assignments', {}),
                               (f'/admin/users/{i["s_b"]}/update', {'action': 'disable'}),
                               ('/admin/years', {'name': '2030'}), ('/admin/settings', {'school_name': 'X'}),
                               (f'/admin/classes/{i["class_a"]}/update', {'action': 'rotate_code'})]:
                self.assertEqual(self.post(c, path, data).status_code, 403, f'{who} {path}')
        db.session.expire_all()
        self.assertEqual(db.session.get(User, i['s_b']).status, 'active')

    def test_signup_flow(self):
        c = app.test_client()
        tok = self.token(c, '/signup')
        base = {'csrf_token': tok, 'first_name': 'New', 'last_name': 'Kid', 'admission_no': '9001',
                'email': 'newkid@riverside-school.ac.ke', 'password': PW, 'password_confirm': PW}
        r = c.post('/signup', data=dict(base, join_code='WRONGCODE'))
        self.assertEqual(User.query.filter_by(email='newkid@riverside-school.ac.ke').count(), 0)
        r = c.post('/signup', data=dict(base, join_code='joinaaaa'))      # case-insensitive
        self.assertEqual(r.status_code, 302)
        u = User.query.filter_by(email='newkid@riverside-school.ac.ke').one()
        self.assertEqual((u.role, u.status), ('student', 'pending'))
        self.assertEqual([e.class_id for e in u.enrollments], [self.ids['class_a']])
        # pending: cannot log in
        c2 = app.test_client()
        tok = self.token(c2, '/login')
        r = c2.post('/login', data={'email': 'newkid@riverside-school.ac.ke', 'password': PW, 'csrf_token': tok})
        self.assertEqual(r.status_code, 200)
        self.assertIn('waiting for approval', r.get_data(as_text=True))
        # teacher of another class cannot approve; teacher of the class can
        self.assertEqual(self.post(self.client_for('t_chem'), f'/students/{u.id}/decide',
                                   {'decision': 'approve'}).status_code, 404)
        self.assertEqual(self.post(self.client_for('s_a'), f'/students/{u.id}/decide',
                                   {'decision': 'approve'}).status_code, 403)
        self.assertEqual(self.post(self.client_for('t_math'), f'/students/{u.id}/decide',
                                   {'decision': 'approve'}).status_code, 302)
        db.session.expire_all()
        self.assertEqual(db.session.get(User, u.id).status, 'active')
        # closed join code
        klass = db.session.get(SchoolClass, self.ids['class_b'])
        klass.join_enabled = False
        db.session.commit()
        tok = self.token(c, '/signup')
        c.post('/signup', data=dict(base, csrf_token=tok, email='kid2@riverside-school.ac.ke', join_code='JOINBBBB'))
        self.assertEqual(User.query.filter_by(email='kid2@riverside-school.ac.ke').count(), 0)
        klass.join_enabled = True
        db.session.commit()

    def test_disabled_user_is_logged_out(self):
        c = self.client_for('t_chem')
        self.assertEqual(c.get('/questions').status_code, 200)
        u = db.session.get(User, self.ids['t_chem'])
        u.status = 'disabled'
        db.session.commit()
        try:
            self.assertEqual(c.get('/questions').status_code, 302)
        finally:
            u.status = 'active'
            db.session.commit()

    def test_login_lockout(self):
        c = app.test_client()
        for _ in range(5):
            tok = self.token(c, '/login')
            c.post('/login', data={'email': 'sb@school.test', 'password': 'wrong', 'csrf_token': tok})
        tok = self.token(c, '/login')
        r = c.post('/login', data={'email': 'sb@school.test', 'password': PW, 'csrf_token': tok})
        self.assertEqual(r.status_code, 429)
        u = db.session.get(User, self.ids['s_b'])
        db.session.refresh(u)
        u.locked_until = None
        db.session.commit()

    def test_forced_password_change(self):
        u = db.session.get(User, self.ids['t_none'])
        u.must_change_password = True
        db.session.commit()
        c = app.test_client()
        tok = self.token(c, '/login')
        c.post('/login', data={'email': 'tnone@school.test', 'password': PW, 'csrf_token': tok})
        r = c.get('/questions')
        self.assertEqual(r.status_code, 302)
        self.assertIn('/change-password', r.headers['Location'])
        u.must_change_password = False
        db.session.commit()

    def test_open_redirect_blocked(self):
        c = app.test_client()
        tok = self.token(c, '/login')
        r = c.post('/login?next=https://evil.example/x',
                   data={'email': 'sa@school.test', 'password': PW, 'csrf_token': tok})
        self.assertEqual(r.status_code, 302)
        self.assertNotIn('evil.example', r.headers['Location'])

    def test_last_admin_cannot_be_removed(self):
        c = self.client_for('admin')
        r = self.post(c, f'/admin/users/{self.ids["admin"]}/update', {'action': 'disable'})
        db.session.expire_all()
        self.assertEqual(db.session.get(User, self.ids['admin']).status, 'active')

    def test_admin_moves_student(self):
        c = self.client_for('admin')
        self.assertIn('Move', c.get('/admin/users?role=student').get_data(as_text=True))
        r = self.post(c, f'/admin/users/{self.ids["s_disabled"]}/update',
                      {'action': 'move_class', 'class_id': str(self.ids['class_b'])})
        self.assertEqual(r.status_code, 302)
        u = db.session.get(User, self.ids['s_disabled'])
        self.assertEqual([e.class_id for e in u.enrollments], [self.ids['class_b']])

    def test_audit_written(self):
        n = AuditLog.query.filter_by(action='login').count()
        self.client_for('t_math')
        self.assertEqual(AuditLog.query.filter_by(action='login').count(), n + 1)


if __name__ == '__main__':
    unittest.main()
