"""Build the ResearchNest admin & teacher guide (PDF).

    venv/bin/python docs/build_staff_guide.py static/fonts docs/ResearchNest-Staff-Guide.pdf
"""
import sys
from datetime import date

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (CondPageBreak, KeepTogether, ListFlowable, ListItem, PageBreak,
                                Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)

FONTS, OUT = sys.argv[1], sys.argv[2]
pdfmetrics.registerFont(TTFont('DV', f'{FONTS}/DejaVuSans.ttf'))
pdfmetrics.registerFont(TTFont('DVB', f'{FONTS}/DejaVuSans-Bold.ttf'))
pdfmetrics.registerFontFamily('DV', normal='DV', bold='DVB', italic='DV', boldItalic='DVB')

INK = colors.HexColor('#1f2937')
MUTED = colors.HexColor('#6b7280')
ACCENT = colors.HexColor('#4338ca')
ACCENT_BG = colors.HexColor('#eef2ff')
TIP_BG, TIP_BAR = colors.HexColor('#ecfdf5'), colors.HexColor('#059669')
WARN_BG, WARN_BAR = colors.HexColor('#fffbeb'), colors.HexColor('#d97706')
RULE = colors.HexColor('#e5e7eb')

def st(name, **kw):
    base = dict(fontName='DV', fontSize=10, leading=14.5, textColor=INK)
    base.update(kw)
    return ParagraphStyle(name, **base)

S = {
    'body': st('body', spaceAfter=6),
    'small': st('small', fontSize=8.5, leading=12, textColor=MUTED),
    'h1': st('h1', fontName='DVB', fontSize=19, leading=24, textColor=ACCENT, spaceBefore=4, spaceAfter=10),
    'h2': st('h2', fontName='DVB', fontSize=13, leading=17, spaceBefore=12, spaceAfter=6),
    'h3': st('h3', fontName='DVB', fontSize=10.5, leading=14, spaceBefore=8, spaceAfter=3),
    'cell': st('cell', fontSize=9, leading=12.5),
    'cellb': st('cellb', fontName='DVB', fontSize=9, leading=12.5),
    'cellh': st('cellh', fontName='DVB', fontSize=9, leading=12.5, textColor=colors.white),
    'box': st('box', fontSize=9.5, leading=13.5),
    'cover_t': st('ct', fontName='DVB', fontSize=30, leading=36, textColor=colors.white),
    'cover_s': st('cs', fontSize=13, leading=18, textColor=colors.HexColor('#c7d2fe')),
    'toc': st('toc', fontSize=10.5, leading=18),
}

def P(t, s='body'):
    return Paragraph(t, S[s])

def steps(items):
    return ListFlowable([ListItem(P(i), leftIndent=14, value=n + 1) for n, i in enumerate(items)],
                        bulletType='1', bulletFontName='DVB', bulletFontSize=9.5, leftIndent=14,
                        bulletColor=ACCENT, spaceAfter=6)

def bullets(items):
    return ListFlowable([ListItem(P(i), leftIndent=12) for i in items], bulletType='bullet',
                        start='•', bulletFontName='DV', leftIndent=12, bulletColor=ACCENT, spaceAfter=6)

def callout(text, kind='tip'):
    bg, bar, label = {'tip': (TIP_BG, TIP_BAR, 'Tip'), 'warn': (WARN_BG, WARN_BAR, 'Important'),
                      'note': (ACCENT_BG, ACCENT, 'Note')}[kind]
    t = Table([[P(f'<b>{label}.</b> {text}', 'box')]], colWidths=[170 * mm])
    t.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), bg), ('LINEBEFORE', (0, 0), (0, -1), 3, bar),
                           ('LEFTPADDING', (0, 0), (-1, -1), 9), ('RIGHTPADDING', (0, 0), (-1, -1), 9),
                           ('TOPPADDING', (0, 0), (-1, -1), 6), ('BOTTOMPADDING', (0, 0), (-1, -1), 7)]))
    return KeepTogether([Spacer(1, 3), t, Spacer(1, 7)])

def table(rows, widths, header=True):
    data = [[P(c, 'cellh' if header and r == 0 else 'cell') if isinstance(c, str) else c for c in row]
            for r, row in enumerate(rows)]
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1 if header else 0)
    style = [('GRID', (0, 0), (-1, -1), 0.5, RULE), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
             ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6),
             ('TOPPADDING', (0, 0), (-1, -1), 4), ('BOTTOMPADDING', (0, 0), (-1, -1), 5)]
    if header:
        style += [('BACKGROUND', (0, 0), (-1, 0), ACCENT)]
        style += [('BACKGROUND', (0, r), (-1, r), colors.HexColor('#f9fafb')) for r in range(2, len(rows), 2)]
    t.setStyle(TableStyle(style))
    return KeepTogether([t, Spacer(1, 8)]) if len(rows) <= 12 else t

def path(*parts):
    return ' → '.join(f'<b>{p}</b>' for p in parts)

def section(title, anchor):
    return [CondPageBreak(60 * mm), P(f'<a name="{anchor}"/>{title}', 'h2')]

# ---------------------------------------------------------------------------
story = []

# Cover
cover = Table([[P('ResearchNest', 'cover_s')], [Spacer(1, 6)], [P('Guide for administrators<br/>and teachers', 'cover_t')],
               [Spacer(1, 14)],
               [P('Setting up the school, managing classes and accounts, building the question bank, '
                  'and sharing papers with students.', 'cover_s')]],
              colWidths=[170 * mm])
cover.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), ACCENT), ('LEFTPADDING', (0, 0), (-1, -1), 18),
                           ('RIGHTPADDING', (0, 0), (-1, -1), 18), ('TOPPADDING', (0, 0), (0, 0), 28),
                           ('BOTTOMPADDING', (0, -1), (-1, -1), 30)]))
story += [Spacer(1, 70 * mm), cover, Spacer(1, 10 * mm),
          P('For staff of the school. Students do not need this guide.', 'small'), PageBreak()]
contents = [
    ('1', 'How the system works', 'how'), ('2', 'Signing in and passwords', 'signin'),
    ('A', 'Administrators', 'admin'), ('A1', 'Start-of-year checklist', 'checklist'),
    ('A2', 'School settings and academic years', 'settings'), ('A3', 'Classes and join codes', 'classes'),
    ('A4', 'Subjects', 'subjects'), ('A5', 'Teacher and admin accounts', 'accounts'),
    ('A6', 'Teaching assignments', 'assign'), ('A7', 'Managing students', 'students'),
    ('A8', 'Audit log', 'audit'), ('A9', 'Keeping the system safe', 'safe'),
    ('B', 'Teachers', 'teacher'), ('B1', 'Your dashboard', 'dash'), ('B2', 'Units and topics', 'units'),
    ('B3', 'Uploading a past paper', 'upload'), ('B4', 'Checking extracted questions', 'review'),
    ('B5', 'Sharing with students', 'share'), ('B6', 'Generating a paper', 'generate'),
    ('B7', 'Publishing a paper to a class', 'publish'), ('B8', 'Your classes and approving students', 'approve'),
    ('B9', 'What students see', 'studentview'), ('C', 'Troubleshooting', 'faq'),
    ('D', 'Who can do what', 'matrix'),
]
story.append(P('Contents', 'h2'))
for num, title, anchor in contents:
    indent = '' if len(num) == 1 else '&nbsp;' * 6
    weight = 'b' if len(num) == 1 else 'font'
    story.append(P(f'{indent}<{weight}><a href="#{anchor}" color="#1f2937">{num}&nbsp;&nbsp;{title}</a></{weight}>', 'toc'))
story.append(PageBreak())

# 1 How it works
story += [P('<a name="how"/>1&nbsp;&nbsp;How the system works', 'h1'),
          P('ResearchNest keeps the school\'s past papers and turns them into a question bank. Teachers build '
            'exams and revision papers from it and release them to their classes. Students see only what '
            'their teachers have shared with their class.'),
          P('There are three kinds of account. Each person has exactly one.', 'body'),
          table([['Role', 'Who', 'Account created by', 'Main jobs'],
                 ['<b>Admin</b>', 'ICT / exams office', 'Another admin (the first one on the set-up page)',
                  'Classes, join codes, accounts, which teacher teaches what, audit log'],
                 ['<b>Teacher</b>', 'Subject teachers', 'An admin, with a temporary password',
                  'Past papers, question bank, generating and publishing papers, approving students'],
                 ['<b>Student</b>', 'Learners', 'The student, with a class join code; a teacher approves it',
                  'Assigned papers, past papers, practice papers']],
                [22, 30, 50, 68]),
          P('Four ideas hold everything together:', 'h3'),
          bullets(['<b>Classes</b> (e.g. "Form 2 East") belong to an academic year. Students join a class with '
                   'its join code.',
                   '<b>Teaching assignments</b> link a teacher, a class and a subject ("Ms Wanjiru teaches '
                   'Computer Studies to Form 2 East"). A teacher sees <i>only</i> the subjects and classes in '
                   'their assignments. A student sees the subjects taught to their class.',
                   '<b>Question visibility.</b> Every question is either <b>exam only</b> (never shown to '
                   'students; the default) or <b>practice</b> (students may get it in practice papers).',
                   '<b>Publishing.</b> A generated paper is private to the teacher who made it until it is '
                   'published to a class. Students see it only from its release time.']),
          callout('If someone opens a page or file they are not allowed to see, the system answers '
                  '"not found". It does not reveal that the item exists.', 'note')]

# 2 Sign-in
story += section('2&nbsp;&nbsp;Signing in and passwords', 'signin')
story += [bullets(['Sign in with your email and password. Your role decides the menus you see.',
                   'New accounts get a <b>temporary password</b>. At first sign-in you must choose your own '
                   'before you can do anything else.',
                   'Passwords need <b>at least 8 characters, with a letter and a number</b>.',
                   'After <b>5 wrong passwords</b> the account is locked for 10 minutes.',
                   'You are signed out after 8 hours. Use <b>your name (top right) → Logout</b> on shared computers.',
                   'Change your password any time: <b>your name → Change password</b>.']),
          callout('Forgotten password? Ask an admin to reset it. Teachers cannot reset passwords.', 'tip')]

# Part A
story += [PageBreak(), P('<a name="admin"/>A&nbsp;&nbsp;Administrators', 'h1'),
          P('Admin pages are under the <b>Admin</b> menu: <b>School setup &amp; classes</b>, <b>Users</b>, '
            '<b>Subjects</b> and <b>Audit log</b>. Admins can also use every teacher page for every subject.')]

story += section('A1&nbsp;&nbsp;Start-of-year checklist', 'checklist')
story += [steps([f'{path("Admin", "School setup")}: check the school name and make the new academic year '
                 '<b>current</b>.',
                 'Add the year\'s <b>classes</b>. Each class gets a join code automatically.',
                 f'{path("Admin", "Subjects")}: add any subject that is missing.',
                 f'{path("Admin", "Users")}: create accounts for new teachers.',
                 f'{path("School setup", "Teaching assignments")}: assign every teacher to each class and '
                 'subject they teach.',
                 'Print the join slips (printer button next to each class) and give them to class teachers.',
                 'Ask teachers to approve their students and to share past papers and practice questions.',
                 'At the end of the year, <b>archive</b> last year\'s classes and close their sign-up.']),
          callout('On a brand-new installation the first page is a one-time <b>set-up page</b> that creates the '
                  'first admin account and the school name. It disappears once an admin exists.', 'note')]

story += section('A2&nbsp;&nbsp;School settings and academic years', 'settings')
story += [P(f'Open {path("Admin", "School setup")}.'),
          bullets(['<b>School name</b> appears in the menu bar, on the sign-in page and at the top of every '
                   'generated paper.',
                   '<b>Practice papers / student / day</b> limits how many practice papers one student can make '
                   'per day (default 20). Set 0 to switch practice off.',
                   '<b>Academic years</b>: add next year in advance; click a year to make it current. New classes '
                   'default to the current year.'])]

story += section('A3&nbsp;&nbsp;Classes and join codes', 'classes')
story += [P('Add a class with a name (e.g. "Form 2 East"), an optional level ("Form 2") and its academic year. '
            'The class list then shows each class\'s students, pending sign-ups and join code.'),
          table([['Button', 'What it does'],
                 ['<b>New code</b>', 'Creates a new join code. The old code stops working at once. Use it if a '
                  'code has been shared outside the class.'],
                 ['<b>Close / Open sign-up</b>', 'Stops or allows new sign-ups with the code. Close it once the '
                  'class is complete.'],
                 ['<b>Set expiry</b>', 'The code stops working after this date and time. Leave it empty for no '
                  'expiry.'],
                 ['<b>Printer icon</b>', 'Opens a printable page of 10 join slips with the sign-up address and code.'],
                 ['<b>Archive / Restore</b>', 'Hides an old class from teachers and students. History is kept.']],
                [42, 128]),
          callout('Join codes only let a student <i>request</i> an account. Nobody gets in until a teacher of that '
                  'class (or an admin) approves them.', 'note')]

story += section('A4&nbsp;&nbsp;Subjects', 'subjects')
story += [P(f'{path("Admin", "Subjects")}: add a subject with its <b>name</b>, a short <b>code</b> (e.g. '
            '"CS101", must be unique) and a department. Only admins add subjects. The units and topics '
            'inside a subject can be managed by its teachers (see B2).')]

story += section('A5&nbsp;&nbsp;Teacher and admin accounts', 'accounts')
story += [steps([f'{path("Admin", "Users")} → <b>New account</b>.',
                 'Choose the role (<b>Teacher</b> or <b>Admin</b>), enter name and email, and type a temporary '
                 'password (8+ characters, a letter and a number).',
                 'Click <b>Create account</b> and give the person their email and temporary password in person.',
                 'They must choose their own password the first time they sign in.']),
          P('Each row in the user list has these controls:', 'h3'),
          table([['Control', 'Use'],
                 ['<b>Role</b> drop-down', 'Change someone\'s role. Changing a teacher to another role removes '
                  'their teaching assignments.'],
                 ['<b>Deactivate</b>', 'Blocks sign-in immediately (also signs them out). Use this instead of '
                  'deleting, so their papers and history are kept.'],
                 ['<b>Re-activate</b>', 'Gives access back and clears any login lock.'],
                 ['<b>Key icon</b>', 'Reset the password to a new temporary one; they must change it at next sign-in.'],
                 ['Filters', 'Search by name, email or admission number; filter by role or status '
                  '(active / pending / disabled).']],
                [38, 132]),
          callout('The system always keeps at least one active admin; you cannot deactivate yourself or remove the '
                  'last admin. It is good practice to have two admins.', 'tip')]

story += section('A6&nbsp;&nbsp;Teaching assignments', 'assign')
story += [P(f'At the bottom of {path("Admin", "School setup")}, choose a <b>teacher</b>, a <b>subject</b> and a '
            '<b>class</b>, then click <b>Assign</b>. Add one line for every class a teacher teaches each subject to.'),
          bullets(['A teacher with no assignments sees an empty question bank and a reminder to contact the admin.',
                   'Removing an assignment (red ×) takes away access at once. Papers the teacher already made stay '
                   'with them; papers already published to that class stay published until withdrawn.']),
          callout('Teachers only see the subjects in their assignments. If a teacher says a subject or class is '
                  'missing, check this table first.', 'warn')]

story += section('A7&nbsp;&nbsp;Managing students', 'students')
story += [bullets(['Students normally sign up themselves with the join code. You can also create a student on the '
                   'Users page (choose role Student and their class).',
                   'Pending students appear on the class page for their teachers and with status <b>pending</b> on '
                   'the Users page, where admins can approve them too.',
                   'To move a student to another class, pick the class next to their name on the Users page and '
                   'click <b>Move</b>. To remove access, click <b>Deactivate</b>.',
                   'Students cannot change their own class.'])]

story += section('A8&nbsp;&nbsp;Audit log', 'audit')
story += [P(f'{path("Admin", "Audit log")} records sign-ins, locked accounts, uploads, deletions, moves, '
            'publishing, approvals, role and assignment changes, with the time, person and computer address. '
            'Filter by action (e.g. "published", "deleted") or click a name to see only that person. Entries '
            'cannot be edited.')]

story += section('A9&nbsp;&nbsp;Keeping the system safe', 'safe')
story += [bullets(['<b>Back up</b> the file <font face="DV">instance/researchnest.db</font> and the folder '
                   '<font face="DV">instance/uploads</font> regularly (for example every week and before every '
                   'update). The database is upgraded automatically when a new version starts.',
                   'Keep the file <font face="DV">instance/secret_key</font> private and do not delete it; it '
                   'protects sign-in sessions. Replacing it signs everyone out.',
                   'When the system is served over HTTPS, set the environment variable '
                   '<font face="DV">RESEARCHNEST_HTTPS=1</font> so cookies are only sent securely.',
                   'Deactivate accounts of staff who leave on their last day.',
                   'Review the audit log now and then, especially around exam periods.'])]

# Part B
story += [PageBreak(), P('<a name="teacher"/>B&nbsp;&nbsp;Teachers', 'h1'),
          P('Everything you see is limited to the subjects and classes the admin has assigned to you. The menu '
            'has <b>Classes</b>, <b>Question bank</b> and <b>Papers</b>.')]

story += section('B1&nbsp;&nbsp;Your dashboard', 'dash')
story += [bullets(['Counts of your classes, past paper documents, questions and papers.',
                   'A blue bar when <b>students are waiting for approval</b>. Click it to review them.',
                   'A yellow bar when questions are <b>not assigned to a unit</b>. Click it to fix them.',
                   'Your subjects with their units and number of questions, your recent papers and your classes.'])]

story += section('B2&nbsp;&nbsp;Units and topics', 'units')
story += [P(f'{path("Question bank", "Units")} and {path("Question bank", "Topics")}. Units are the chapters of '
            'a subject ("Data Representation"); topics are smaller parts of a unit ("Binary addition").'),
          bullets(['Add units <b>before</b> uploading papers, so questions can be sorted automatically.',
                   'Good names and short descriptions with key words ("binary, hexadecimal, two\'s complement") '
                   'make the automatic sorting more accurate.',
                   'Deleting a unit keeps its questions; they simply become unassigned.'])]

story += section('B3&nbsp;&nbsp;Uploading a past paper', 'upload')
story += [steps([f'{path("Question bank", "Upload past paper")}.',
                 'Choose the PDF, give it a title, choose the subject, type of document, year and term.',
                 'Click <b>Upload</b>. A progress page shows reading, figures, saving and sorting into units. '
                 'Most papers take a few seconds.',
                 'When it finishes, open the document to check the questions.']),
          callout('Use PDFs with real text (exported from Word or the exam board). A scanned photo of a paper has '
                  'no text to read, so no questions will be found.', 'warn'),
          P('Questions keep their numbering, sub-parts (a), (b), (i), (ii), marks, tables, diagrams and formulas. '
            'Diagrams are cut out of the paper and kept with their question.')]

story += section('B4&nbsp;&nbsp;Checking extracted questions', 'review')
story += [P('Open a document from <b>Question bank → Past paper documents</b>. Each question shows its number, page, '
            'type, any figure, and its sharing badge. Changes save as soon as you pick them:'),
          table([['Field', 'Meaning'],
                 ['Unit / Topic', 'Where the question belongs. "auto 72%" means chosen automatically; "manual" '
                  'means set by a person.'],
                 ['Marks', 'Used to make papers add up to the total you ask for.'],
                 ['Difficulty', 'Easy / Medium / Hard; used for the difficulty mix.'],
                 ['Exam / Practice', 'Who may see the question (see B5).']],
                [36, 134]),
          P('Buttons at the top of the document:', 'h3'),
          bullets(['<b>Re-categorise into units</b>: sort again after adding or renaming units. Your manual choices '
                   'are kept.',
                   '<b>Re-extract questions</b>: read the PDF again from scratch. This removes manual edits.',
                   '<b>Move</b>: file the document under another of your subjects.',
                   '<b>Delete document</b>: removes the document and all its questions.']),
          P('<b>Question bank → All questions</b> lists every question in your subjects, with filters for unit, '
            'topic, difficulty, unassigned questions and text search.')]

story += section('B5&nbsp;&nbsp;Sharing with students', 'share')
story += [P('Nothing is shown to students until you share it. On a document page, the <b>Students</b> bar has:'),
          table([['Control', 'Effect'],
                 ['<b>Show in students\' library</b>', 'Students taking this subject can open and download the '
                  'whole PDF under <b>Past papers</b>. Click again to remove it.'],
                 ['<b>Share all for practice</b>', 'Every question in the document may be used in students\' '
                  'practice papers.'],
                 ['<b>Make all exam-only</b>', 'No question from this document is shown to students.'],
                 ['Per question: <b>Exam / Practice</b>', 'Fine-tune single questions, e.g. keep the questions you '
                  'plan to use in the next exam as exam-only.']],
                [52, 118]),
          callout('Questions you will use in a real exam should stay <b>exam only</b>. Students build practice '
                  'papers themselves, so any practice question can be seen by any student in your classes.', 'warn'),
          P(f'{path("Question bank", "Students\' library view")} shows exactly what students see.')]

story += section('B6&nbsp;&nbsp;Generating a paper', 'generate')
story += [steps([f'{path("Papers", "Generate paper")}.',
                 'Choose the <b>paper type</b>: <b>Exam</b> or <b>Revision / homework</b>. Both stay private until '
                 'you publish them.',
                 'Enter the title, subject, units (hold Ctrl to pick several), optional topics, total marks, '
                 'time allowed and the easy / medium / hard mix (must add up to 100%).',
                 'Click <b>Preview</b>. The preview looks exactly like the printed paper: cover box, instructions, '
                 'one section per unit, sub-parts grouped, diagrams in place.',
                 'Not happy? <b>Pick a different set</b> chooses other questions. When it looks right, click '
                 '<b>Generate Paper</b>; the PDF downloads and is saved under <b>Papers → My papers</b>.']),
          bullets(['Exam papers use <b>all</b> your questions, including exam-only ones.',
                   'If there are not enough questions for the marks you asked for, a warning tells you how many '
                   'marks could be filled. Upload more papers or choose more units.',
                   'The paper header shows the school name; long questions break only between parts, never in the '
                   'middle of a part.'])]

story += section('B7&nbsp;&nbsp;Publishing a paper to a class', 'publish')
story += [steps([f'{path("Papers", "My papers & publishing")}.',
                 'On the paper\'s card click <b>Publish to a class</b>.',
                 'Choose the class (only classes you teach that subject to are listed).',
                 'Set the <b>release</b> date and time (empty = now), an optional <b>due</b> date and optional '
                 'instructions, then click <b>Publish</b>.']),
          bullets(['Before the release time the paper is completely invisible to students, even with a direct link. '
                   'Schedule exams for the start of the exam session.',
                   'Publishing again to the same class updates the release time, due date and instructions.',
                   '<b>withdraw</b> on the card (or the × on the class page) removes the paper from the class at once.',
                   'Deleting a paper also withdraws it from every class.']),
          callout('Each card shows where the paper is published and whether it is released yet ("from 23 Dec 08:00" '
                  'in amber means scheduled). "Private — not published" means no student can see it.', 'tip')]

story += section('B8&nbsp;&nbsp;Your classes and approving students', 'approve')
story += [P('<b>Classes</b> lists your classes. A class page shows:'),
          bullets(['<b>Waiting for approval</b>: new sign-ups with name, admission number and email. Check them '
                   'against your class list, then <b>Approve</b> or <b>Reject</b>.',
                   '<b>Students</b>: everyone in the class and how many practice papers each made in the last 30 days.',
                   '<b>Papers published to this class</b> by you, with release and due dates, and a button to withdraw.',
                   'The class join code (while sign-up is open), to read out or write on the board.']),
          callout('Reject anyone you do not recognise. A rejected account cannot sign in; an admin can re-activate it '
                  'if it was a mistake.', 'warn')]

story += section('B9&nbsp;&nbsp;What students see', 'studentview')
story += [table([['Student page', 'Contents'],
                 ['<b>Home</b>', 'Their class and subjects, latest released papers, practice used today.'],
                 ['<b>Assigned papers</b>', 'Papers published to their class whose release time has passed, '
                  'with instructions and due dates.'],
                 ['<b>Practice</b>', 'Build a paper for one of their subjects (choose units, marks, minutes) from '
                  'practice questions only, up to the daily limit.'],
                 ['<b>Past papers</b>', 'Documents you added to the students\' library, for their subjects only.']],
                [40, 130]),
          P('Students never see the question bank, exam-only questions, unreleased papers, other classes\' papers, '
            'other students, or any teacher or admin page.')]

# C FAQ
story += [PageBreak(), P('<a name="faq"/>C&nbsp;&nbsp;Troubleshooting', 'h1'),
          table([['Problem', 'What to do'],
                 ['A teacher sees no subjects or an empty question bank.',
                  'They have no teaching assignment. Admin: School setup → Teaching assignments.'],
                 ['A student says the join code does not work.',
                  'Check the code on the class row: sign-up may be closed, expired, or the code was renewed. '
                  'Codes are not case-sensitive.'],
                 ['A student signed up but cannot sign in.',
                  'The account is waiting for approval. A teacher of the class approves it on the class page.'],
                 ['"Too many failed attempts".', 'Wait 10 minutes, or an admin clicks Re-activate on the Users page.'],
                 ['A student cannot see a paper I published.',
                  'Check the release time on the paper card, and that the student is in that class and approved.'],
                 ['Students have no practice questions.',
                  'Questions are exam-only by default. Share them for practice on the document page (B5).'],
                 ['Questions are "not assigned to a unit".',
                  'Add units with clear descriptions, then click Re-categorise on the document, or set units by hand.'],
                 ['No questions were found in an uploaded PDF.',
                  'The PDF is probably a scan (an image). Use a text PDF.'],
                 ['"Add class" is greyed out.', 'Add an academic year first (School setup → Academic years).'],
                 ['"Not found" on a page that exists.',
                  'The item is outside your subjects or classes. Ask an admin to check your assignments.'],
                 ['Somebody left the school.', 'Admin: Users → Deactivate. Their history is kept.']],
                [62, 108])]

# D matrix
Y, N = '✓', '—'
story += [PageBreak(), P('<a name="matrix"/>D&nbsp;&nbsp;Who can do what', 'h1')]
story += [table([['Action', 'Admin', 'Teacher', 'Student'],
                 ['Classes, join codes, academic years, settings', Y, N, N],
                 ['Create and deactivate accounts, reset passwords', Y, N, N],
                 ['Assign teachers to classes and subjects', Y, N, N],
                 ['Add subjects', Y, N, N],
                 ['Units and topics', Y, 'own subjects', N],
                 ['Upload, edit, move, delete past papers', Y, 'own subjects', N],
                 ['Question bank; set unit, marks, exam / practice', Y, 'own subjects', N],
                 ['Add a past paper to the students\' library', Y, 'own subjects', N],
                 ['Generate exam and revision papers', Y, 'own subjects', N],
                 ['See and download generated papers', 'all', 'own papers', 'released to their class'],
                 ['Publish a paper to a class', Y, 'classes they teach it to', N],
                 ['Approve or reject new students', Y, 'their classes', N],
                 ['See students and practice activity', Y, 'their classes', N],
                 ['Practice papers', N, N, 'own subjects, practice questions only'],
                 ['Past papers library', Y, 'own subjects', 'own subjects, shared items'],
                 ['Audit log', Y, N, N]],
                [78, 22, 34, 36]),
          P('"Own subjects" and "their classes" mean the ones in the teacher\'s teaching assignments. A student\'s '
            'subjects are the subjects taught to their class.', 'small')]


class Numbered(Canvas):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            if self._pageNumber > 1:
                self.setStrokeColor(RULE)
                self.line(20 * mm, 287 * mm, 190 * mm, 287 * mm)
                self.setFont('DV', 8)
                self.setFillColor(MUTED)
                self.drawString(20 * mm, 289.5 * mm, 'ResearchNest — Guide for administrators and teachers')
                self.drawRightString(190 * mm, 10 * mm, f'Page {self._pageNumber} of {total}')
                self.drawString(20 * mm, 10 * mm, f'Version {date.today():%B %Y}')
            super().showPage()
        super().save()


doc = SimpleDocTemplate(OUT, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                        bottomMargin=18 * mm, title='ResearchNest — Guide for administrators and teachers',
                        author='ResearchNest', subject='Staff guide')
doc.build(story, canvasmaker=Numbered)
print('written', OUT)
