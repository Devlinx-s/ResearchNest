# ResearchNest for schools: roles, structure and permissions plan

Status: **approved 2026-12-22**, being built on branch `school-roles`.

## 1. Decisions taken

| Question | Decision |
|---|---|
| Accounts | Students self-register with a **class join code**, then wait for **approval** by a teacher of that class or an admin; teachers and admins are created only by an admin |
| Student features | **Practice papers**, **assigned papers**, **past papers library** (no research library) |
| Teacher scope | **Only subjects they are assigned to** |
| Structure | **Classes/streams** (e.g. "Form 2 East") with students enrolled and teachers linked per class + subject |

## 2. What is wrong today (must be fixed before a school uses it)

1. Only two roles exist: admin and "everyone else".
2. Public signup gives any visitor full access: upload papers, see the whole question bank, generate papers, and download **anyone's** generated exam (no ownership check).
3. Data-changing admin actions run on plain GET links (approve/reject paper, toggle admin), so another website can trigger them while an admin is logged in.
4. Secret key falls back to `dev-key-123`; a demo admin with password `admin123` is seeded.
5. Figures, unit/topic APIs and question documents are not scoped to the user.
6. No audit trail of who did what.

## 3. Roles

| Role | Who | Created by |
|---|---|---|
| **Admin** | School ICT / exams office | First-run setup (one), then other admins |
| **Teacher** | Subject teachers | Admin (temporary password, must change at first login) |
| **Student** | Learners | Self-signup with a class join code |

A user has exactly one role. Accounts can be deactivated (not deleted) so history is kept.

## 4. School structure (new data)

- **Academic year**: "2026", one marked current.
- **Class**: name ("Form 2 East"), level ("Form 2"), academic year, **join code** (can be rotated or switched off by admin), active flag.
- **Enrolment**: student ↔ class for an academic year (one class per student per year).
- **Teaching assignment**: teacher + class + subject ("Ms Wanjiru teaches Computer Studies to Form 2 East").
  - A teacher's subjects = subjects in their assignments.
  - A student's subjects = subjects taught to their class.
- **Question visibility** (per question, with a default per uploaded document):
  - `exam` (default): teachers only, never shown to students.
  - `practice`: may appear in students' practice papers.
- **Past paper library flag** on each uploaded document: `private` (default) or `students` (visible to students taking that subject).
- **Generated paper**: owner, kind (`exam` / `revision`), status (`draft` / `published`).
- **Paper assignment**: generated paper → class, with a **release date/time** (students cannot see it before) and optional due date.
- **Audit log**: who, what, which record, when, IP.

## 5. Permission rules (the contract)

"Own subjects" = subjects the teacher is assigned to. "My subjects" = subjects taught to the student's class.
Anything outside a user's scope returns **404** (we don't reveal that it exists).

| Action | Admin | Teacher | Student |
|---|---|---|---|
| Manage users, classes, academic years, join codes | ✅ | ❌ | ❌ |
| Assign teachers to class + subject | ✅ | ❌ | ❌ |
| Manage subjects / units / topics | ✅ | ✅ own subjects (units & topics only) | ❌ |
| Upload question document (past paper) | ✅ | ✅ own subjects | ❌ |
| View / edit / re-extract / move / delete a document | ✅ | ✅ own subjects | ❌ |
| View question bank, edit questions, set unit/topic/marks | ✅ | ✅ own subjects | ❌ |
| Set question visibility (exam / practice) | ✅ | ✅ own subjects | ❌ |
| Mark a document as past-paper library item | ✅ | ✅ own subjects | ❌ |
| Generate **exam** paper (all questions) | ✅ | ✅ own subjects | ❌ |
| See / download a generated exam paper | ✅ | ✅ only papers they made | ❌ |
| Publish a paper to a class with release date | ✅ | ✅ classes they teach that subject to | ❌ |
| See assigned papers | – | ✅ their classes | ✅ own class, **after release date** |
| Past papers library | ✅ | ✅ own subjects | ✅ my subjects, only items marked for students |
| Generate **practice** paper | – | – | ✅ my subjects, **practice questions only**, capped (e.g. 20 per day) |
| See own practice papers | – | – | ✅ |
| Approve / reject pending students | ✅ | ✅ classes they teach | ❌ |
| See other students' data | ✅ | ✅ students in their classes (names, practice activity) | ❌ |
| Audit log, reports | ✅ | ❌ | ❌ |

## 6. Main flows

**Admin, first day**
1. First-run page creates the admin account (no seeded password).
2. Create the academic year, classes, and subjects (units/topics can be added by teachers).
3. Create teacher accounts; assign each to class + subject.
4. Give each class its join code (printable slip).

**Teacher**
1. Dashboard: my classes and subjects, papers awaiting review, questions without a unit.
2. Upload a past paper → watch extraction → check units/topics/marks.
3. Mark questions as *practice* where suitable; mark the document for the student library if wanted.
4. Generate an exam paper (stays private) or a revision paper → publish to a class with a release time.

**Student**
1. Sign up with name, admission number, email/password and the class join code → account **pending**.
2. A teacher of that class (or an admin) approves it → enrolled and able to log in.
3. Dashboard: my subjects, papers released to my class, library, practice.
4. Practice: choose subject/units and marks → paper built only from practice questions.

## 7. How the rules are enforced (so they hold everywhere)

- One `permissions.py` module holds every rule; routes never check roles ad hoc.
  - Decorators: `@roles_required('teacher', 'admin')`.
  - Scoping queries: `documents_for(user)`, `questions_for(user)`, `papers_for(user)`, `subjects_for(user)`.
  - Object checks: `can(user, 'edit', document)` → 404 when false.
- Templates only show menus and buttons the role can use, but the **server check is the real gate**.
- CSRF protection switched on globally (Flask-WTF `CSRFProtect`); every data change is POST.
- File downloads (PDFs, figures) go through the same permission checks; no direct file URLs.

## 8. Security hardening

- `SECRET_KEY` required outside development; remove seeded `admin123`.
- Password rules (min 8 characters); forced change after an admin reset.
- Login rate limiting (lock out for a few minutes after repeated failures).
- Session timeout; secure, HttpOnly cookies when served over HTTPS.
- Join codes: random, rotatable, can expire; signup rate-limited.
- Audit log for logins, uploads, deletes, publishes, role/assignment changes.

## 9. Existing data migration

- Current admin stays admin.
- Other existing users become **teachers** (no assignments until admin adds them).
- Existing documents stay owned by their uploader; questions default to `exam` visibility; existing generated papers stay private to their creator.
- Research-paper library: hidden from students; kept for admin/teachers (can be switched off fully later).
- Backup taken before migrating.

## 10. Work phases

Work happens on a branch (`school-roles`); `main` only after review.

1. **Foundations**: role column, classes, enrolments, assignments, audit log, migrations; `permissions.py`; global CSRF; GET→POST fixes; secret key and seeded-admin fixes.
2. **Admin area**: first-run setup, users (create, deactivate, reset password), classes and join codes, teaching assignments, academic years.
3. **Teacher area**: scope every question-bank route to own subjects; visibility controls; publish to class.
4. **Student area**: join-code signup, dashboard, assigned papers, library, practice generator.
5. **Hardening**: rate limits, session settings, audit views, password rules.
6. **Verification**:
   - Automated permission tests: every route × {anonymous, student in class A, student in class B, teacher assigned, teacher not assigned, admin} → expected result.
   - Browser walkthrough of each role's flow.

Each phase ends with tests passing and a commit on the branch.

## 11. Confirmed details

- New students are **pending** until approved by a teacher of their class or an admin.
- Existing non-admin users become **teachers**.
- Practice-paper cap: 20 per student per day (admin can change it).
