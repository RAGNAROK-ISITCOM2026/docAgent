-- SYNTHETIC-FIXTURE: generated, no real personal data
--
-- A second developer identity, for browser-driven testing only.
--
-- WHY A SECOND ONE: driving the UI through Playwright means typing a password into a tool call,
-- which puts it in the session transcript and the browser's logs. The operator's DEV_LOGIN_*
-- credential must not go there, so browser tests get their own identity with an invented
-- password that guards nothing else. `tinyauth user create --username pw-test` produced the
-- bcrypt hash; it is appended to TINYAUTH_USERS alongside the operator's, never replacing it.
--
-- Same tenant and same two roles as 0001, so a browser session and a curl session exercise the
-- identical authorization path. external_subject MUST match the tinyauth username, because
-- composition._TENANTS_FOR_PRINCIPAL joins on it.
--
-- DELETE THIS, and the pw-test entry in TINYAUTH_USERS, before any deployment. It is a login
-- whose password is written down in the repository's history.

BEGIN;

SET LOCAL "docagent.tenant_id" = '00000000-0000-4000-8000-00000000d001';

INSERT INTO users (user_id, tenant_id, external_subject, email, full_name, audit_pseudonym)
VALUES ('00000000-0000-4000-8000-00000000e002',
        '00000000-0000-4000-8000-00000000d001',
        'pw-test',
        'synthetic-browser-test@example.invalid',
        'SYNTHETIC Utilisateur Fictif - browser test',
        sha256('SYNTHETIC-browser-test-no-subject'::bytea))
ON CONFLICT DO NOTHING;

INSERT INTO memberships (tenant_id, user_id, role)
VALUES ('00000000-0000-4000-8000-00000000d001', '00000000-0000-4000-8000-00000000e002', 'editor'),
       ('00000000-0000-4000-8000-00000000d001', '00000000-0000-4000-8000-00000000e002', 'reviewer')
ON CONFLICT DO NOTHING;

COMMIT;
