-- =============================================================================
-- 2026-phase2-rbac-operational-roles.sql
-- EkDant School Management Backend — Phase 2: Operational Roles (Non-Wildcard)
-- -----------------------------------------------------------------------------
-- Purpose:
--   Idempotently seed non-wildcard operational custom roles (SCHOOL_ADMIN,
--   ACCOUNTANT, LIBRARIAN, SWEEPER) and ensure default permissions are granted
--   only when a role has no pre-existing custom permission assignments.
--
-- Safety:
--   - Preserves all existing roles, user_roles, and custom role_permissions.
--   - Never assigns wildcard '*' or TEACHER role to non-teaching roles.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

BEGIN;

INSERT INTO roles (role_name, role_label, is_system) VALUES
    ('SCHOOL_ADMIN', 'School Administrator',    FALSE),
    ('ACCOUNTANT',   'Accountant',              FALSE),
    ('LIBRARIAN',    'Librarian',               FALSE),
    ('SWEEPER',      'Sweeper / Support Staff', FALSE)
ON CONFLICT (role_name) DO NOTHING;

-- Ensure core permission codes referenced below exist in permissions table
INSERT INTO permissions (permission_code, permission_name, category) VALUES
    ('academic:read', 'View academic structure', 'Academic'),
    ('academic:write', 'Create / edit academic structure', 'Academic'),
    ('academic:session:activate', 'Switch / activate academic session', 'Academic'),
    ('academic:promote', 'Promote students between sessions', 'Academic'),
    ('timetable:read', 'View timetables', 'Academic'),
    ('timetable:write', 'Manage timetables', 'Academic'),
    ('student:read', 'View student records', 'Student'),
    ('student:write', 'Create / edit student records & enrollments', 'Student'),
    ('admission:read', 'View admission applications', 'Admission'),
    ('admission:review', 'Approve / reject admission applications', 'Admission'),
    ('teacher:read', 'View staff records', 'Staff'),
    ('teacher:write', 'Manage staff & assignments', 'Staff'),
    ('teacher_attendance:read', 'View teacher attendance logs', 'Staff'),
    ('teacher_attendance:write', 'Mark / edit teacher attendance', 'Staff'),
    ('exam:read', 'View exams', 'Exams'),
    ('exam:write', 'Manage exam terms & schedules', 'Exams'),
    ('fee:read', 'View fee structures, dues & receipts', 'Fees'),
    ('fee:write', 'Manage fees, collections & adjustments', 'Fees'),
    ('payroll:read', 'View payroll & salary ledgers', 'Payroll'),
    ('payroll:write', 'Run payroll, payouts & adjustments', 'Payroll'),
    ('notice:read', 'View notices', 'Notices'),
    ('notice:write', 'Publish / manage notices', 'Notices'),
    ('holiday:read', 'View holidays', 'Holidays'),
    ('holiday:write', 'Manage holidays', 'Holidays'),
    ('gallery:read', 'View gallery', 'Gallery'),
    ('gallery:write', 'Manage gallery albums & media', 'Gallery'),
    ('transport:read', 'View transport routes & allocation', 'Transport'),
    ('transport:write', 'Manage transport', 'Transport'),
    ('library:read', 'View library', 'Library'),
    ('library:write', 'Manage library books & issues', 'Library'),
    ('dashboard:read', 'View dashboard & reports', 'Dashboard')
ON CONFLICT (permission_code) DO NOTHING;

-- Grant SCHOOL_ADMIN default permissions only if SCHOOL_ADMIN currently has no permissions
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r
JOIN permissions p ON p.permission_code IN (
    'academic:read', 'academic:write', 'academic:session:activate', 'academic:promote',
    'timetable:read', 'timetable:write',
    'student:read', 'student:write',
    'admission:read', 'admission:review',
    'teacher:read', 'teacher:write',
    'teacher_attendance:read', 'teacher_attendance:write',
    'exam:read', 'exam:write',
    'fee:read', 'fee:write',
    'payroll:read', 'payroll:write',
    'notice:read', 'notice:write',
    'holiday:read', 'holiday:write',
    'gallery:read', 'gallery:write',
    'transport:read', 'transport:write',
    'library:read', 'library:write',
    'dashboard:read'
)
WHERE r.role_name = 'SCHOOL_ADMIN'
  AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id)
ON CONFLICT DO NOTHING;

-- Grant ACCOUNTANT default permissions only if ACCOUNTANT currently has no permissions
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r
JOIN permissions p ON p.permission_code IN (
    'fee:read', 'fee:write',
    'payroll:read', 'payroll:write',
    'student:read', 'teacher:read', 'dashboard:read'
)
WHERE r.role_name = 'ACCOUNTANT'
  AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id)
ON CONFLICT DO NOTHING;

-- Grant LIBRARIAN default permissions only if LIBRARIAN currently has no permissions
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r
JOIN permissions p ON p.permission_code IN (
    'library:read', 'library:write',
    'student:read', 'teacher:read', 'dashboard:read'
)
WHERE r.role_name = 'LIBRARIAN'
  AND NOT EXISTS (SELECT 1 FROM role_permissions rp WHERE rp.role_id = r.id)
ON CONFLICT DO NOTHING;

-- SWEEPER intentionally has zero admin permissions.

COMMIT;
