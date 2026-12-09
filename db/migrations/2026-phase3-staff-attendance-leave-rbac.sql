-- =============================================================================
-- 2026-phase3-staff-attendance-leave-rbac.sql
-- EkDant School Management Backend — Phase 3: Staff Leave & Attendance Permissions
-- -----------------------------------------------------------------------------
-- Purpose:
--   Idempotently insert Phase 3 granular leave permissions (staff_leave:read,
--   staff_leave:write, staff_leave:approve), ensure teacher_attendance:read/write
--   exist, grant system ADMIN / SUPER_ADMIN coverage, and safely backfill
--   SCHOOL_ADMIN defaults only when SCHOOL_ADMIN holds no staff_leave grants yet.
--
-- Safety:
--   - Additive and idempotent (safe to run multiple times).
--   - Never modifies or removes existing custom role permissions.
--   - Never grants attendance or leave admin permissions to ACCOUNTANT,
--     LIBRARIAN, SWEEPER, TEACHER, PARENT, or STUDENT.
-- =============================================================================
\set ON_ERROR_STOP on
\set QUIET off

BEGIN;

INSERT INTO permissions (permission_code, permission_name, category) VALUES
    ('teacher_attendance:read',  'View staff attendance logs',              'Staff'),
    ('teacher_attendance:write', 'Mark / edit staff attendance',            'Staff'),
    ('staff_leave:read',         'View staff leave requests',               'Staff'),
    ('staff_leave:write',        'Create staff leave requests',             'Staff'),
    ('staff_leave:approve',      'Approve / reject staff leave requests',   'Staff')
ON CONFLICT (permission_code) DO NOTHING;

-- Ensure ADMIN and SUPER_ADMIN roles explicitly hold these catalog permissions
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r
JOIN permissions p ON p.permission_code IN (
    'teacher_attendance:read',
    'teacher_attendance:write',
    'staff_leave:read',
    'staff_leave:write',
    'staff_leave:approve'
)
WHERE r.role_name IN ('ADMIN', 'SUPER_ADMIN')
ON CONFLICT DO NOTHING;

-- Safely grant Phase 3 staff_leave defaults to SCHOOL_ADMIN only if it has not
-- yet received any staff_leave:* grants (preserves subsequent custom edits).
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM roles r
JOIN permissions p ON p.permission_code IN (
    'staff_leave:read',
    'staff_leave:write',
    'staff_leave:approve'
)
WHERE r.role_name = 'SCHOOL_ADMIN'
  AND NOT EXISTS (
      SELECT 1
      FROM role_permissions rp
      JOIN permissions ep ON ep.id = rp.permission_id
      WHERE rp.role_id = r.id
        AND ep.permission_code LIKE 'staff_leave:%'
  )
ON CONFLICT DO NOTHING;

COMMIT;
