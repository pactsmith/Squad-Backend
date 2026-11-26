-- ============================================================================
-- RLS Verification Suite for Synapse Agent Schema (013-020)
-- STATUS: WRITTEN ONLY — NOT EXECUTED. Run on a TEST database after applying
--         013, 012, 014, 015, 016, 017, 018, 019, 020.
--
-- Coverage:
--   Two users in Squad A (owner/admin + member), one user in Squad B (owner/admin),
--   plus anon and service_role:
--     1. Service role can write runs, shadow logs, tool calls, and approvals.
--     2. Anon sees nothing and gets permission denied on all 6 tables + helpers.
--     3. Cross-squad reads return 0 rows on all 6 tables; cross-squad writes fail.
--     4. agent_feedback: users can write/update/delete ONLY their own rows for
--        agent messages in their squad (cannot spoof user_id, edit peers, or
--        rate human messages).
--     5. squad_agent_settings & agent_approvals: plain members can read but
--        cannot write/decide; only squad owners/admins can update settings or
--        approve/reject pending non-expired approvals; cannot re-decide or
--        spoof approver_user_id.
--     6. agent_tool_calls: read_only = false and destructive tool names are
--        rejected by CHECK constraints.
--
-- Runs inside a single transaction and ends with ROLLBACK (no side effects).
-- ============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- 0. Seed synthetic test fixtures (as table owner / postgres)
-- ----------------------------------------------------------------------------
INSERT INTO public.profiles (id, email, username, full_name, avatar_initials)
VALUES
    ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1', 'rls-a-admin@example.com',  'rls_a_admin',  'User A Admin',  'AA'),
    ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2', 'rls-a-member@example.com', 'rls_a_member', 'User A Member', 'AM'),
    ('bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1', 'rls-b-admin@example.com',  'rls_b_admin',  'User B Admin',  'BA')
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.squads (id, title, type, owner_id)
VALUES
    ('rls-squad-a', 'RLS Test Squad A', 'group', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1'),
    ('rls-squad-b', 'RLS Test Squad B', 'group', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1')
ON CONFLICT (id) DO NOTHING;

INSERT INTO public.squad_members (squad_id, user_id, role)
VALUES
    ('rls-squad-a', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1', 'owner'),
    ('rls-squad-a', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2', 'member'),
    ('rls-squad-b', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1', 'owner')
ON CONFLICT (squad_id, user_id) DO NOTHING;

INSERT INTO public.messages (id, squad_id, sender_id, sender_name, text, is_agent, agent_id)
VALUES
    ('rls-msg-a-human', 'rls-squad-a', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2', 'User A Member', 'Prod 502 on auth', false, NULL),
    ('rls-msg-a-agent', 'rls-squad-a', 'tech-lead', 'Tech Lead', 'Checking auth gateway logs.', true, 'tech-lead'),
    ('rls-msg-b-human', 'rls-squad-b', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1', 'User B Admin',  'Staging tests red', false, NULL),
    ('rls-msg-b-agent', 'rls-squad-b', 'qa-agent',  'QA Agent',  'Investigating flaky suite.',  true,  'qa-agent')
ON CONFLICT (id) DO NOTHING;

-- ----------------------------------------------------------------------------
-- 1. Service role path: inserts across service-owned tables succeed
-- ----------------------------------------------------------------------------
SET LOCAL ROLE service_role;

INSERT INTO public.squad_agent_settings (squad_id, agent_id, enabled, chattiness)
VALUES
    ('rls-squad-a', 'tech-lead', true, 'balanced'),
    ('rls-squad-b', 'qa-agent',  true, 'proactive');

INSERT INTO public.agent_runs (id, squad_id, trigger_message_id, agent_id, mode, status, llm_provider, reply_message_id)
VALUES
    ('11111111-1111-1111-1111-111111111111', 'rls-squad-a', 'rls-msg-a-human', 'tech-lead', 'reply',   'replied', 'ollama', 'rls-msg-a-agent'),
    ('22222222-2222-2222-2222-222222222222', 'rls-squad-b', 'rls-msg-b-human', 'qa-agent',  'suggest', 'replied', 'fake',   'rls-msg-b-agent');

INSERT INTO public.agent_decision_shadow_logs (squad_id, message_id, text_hash, intent, chosen_mode, agent_id, reason, latency_ms, run_id, rule_hit, confidence, urgency)
VALUES
    ('rls-squad-a', 'rls-msg-a-human', 'hash_a_1', 'blocker', 'reply',   'tech-lead', 'prod_502',  4.2, '11111111-1111-1111-1111-111111111111', 'blocker_5xx', 0.95, 'high'),
    ('rls-squad-b', 'rls-msg-b-human', 'hash_b_1', 'blocker', 'suggest', 'qa-agent',  'test_fail', 3.8, '22222222-2222-2222-2222-222222222222', 'qa_keyword',  0.88, 'medium');

INSERT INTO public.agent_tool_calls (run_id, squad_id, tool_name, read_only, args_hash, result_summary, status, duration_ms)
VALUES
    ('11111111-1111-1111-1111-111111111111', 'rls-squad-a', 'github_get_pr', true, 'args_hash_a', 'PR #42 clean', 'success', 120.5),
    ('22222222-2222-2222-2222-222222222222', 'rls-squad-b', 'github_list_issues', true, 'args_hash_b', '2 open issues', 'success', 85.0);

INSERT INTO public.agent_approvals (id, run_id, squad_id, requested_action, requested_by_agent, status, expires_at)
VALUES
    ('33333333-3333-3333-3333-333333333333', '11111111-1111-1111-1111-111111111111', 'rls-squad-a', 'open_incident_ticket', 'tech-lead', 'pending', now() + interval '10 minutes'),
    ('44444444-4444-4444-4444-444444444444', '11111111-1111-1111-1111-111111111111', 'rls-squad-a', 'stale_action',         'tech-lead', 'pending', now() - interval '5 minutes'),
    ('55555555-5555-5555-5555-555555555555', '22222222-2222-2222-2222-222222222222', 'rls-squad-b', 'rerun_ci_check',       'qa-agent',  'pending', now() + interval '10 minutes');

-- Destructive tool constraints must reject read_only=false and destructive verbs
DO $$
BEGIN
    BEGIN
        INSERT INTO public.agent_tool_calls (run_id, squad_id, tool_name, read_only, args_hash, status)
        VALUES ('11111111-1111-1111-1111-111111111111', 'rls-squad-a', 'github_get_pr', false, 'h', 'success');
        RAISE EXCEPTION 'FAIL: read_only=false should have been rejected';
    EXCEPTION WHEN check_violation THEN
        NULL; -- Expected
    END;

    BEGIN
        INSERT INTO public.agent_tool_calls (run_id, squad_id, tool_name, read_only, args_hash, status)
        VALUES ('11111111-1111-1111-1111-111111111111', 'rls-squad-a', 'github_delete_branch', true, 'h', 'success');
        RAISE EXCEPTION 'FAIL: destructive tool_name should have been rejected';
    EXCEPTION WHEN check_violation THEN
        NULL; -- Expected
    END;
END $$;

RESET ROLE;

-- ----------------------------------------------------------------------------
-- 2. ANON role: sees nothing and has zero privileges on all 6 tables + helpers
-- ----------------------------------------------------------------------------
SET LOCAL ROLE anon;
SELECT set_config('request.jwt.claims', '{}', true);
SELECT set_config('request.jwt.claim.sub', '', true);

DO $$
DECLARE
    tbl TEXT;
    tables TEXT[] := ARRAY[
        'squad_agent_settings',
        'agent_runs',
        'agent_decision_shadow_logs',
        'agent_tool_calls',
        'agent_approvals',
        'agent_feedback'
    ];
BEGIN
    FOREACH tbl IN ARRAY tables LOOP
        BEGIN
            EXECUTE format('SELECT count(*) FROM public.%I', tbl);
            RAISE EXCEPTION 'FAIL: anon should not have SELECT privilege on %', tbl;
        EXCEPTION WHEN insufficient_privilege THEN
            NULL; -- Expected
        END;
    END LOOP;

    BEGIN
        PERFORM public.is_squad_member('rls-squad-a');
        RAISE EXCEPTION 'FAIL: anon should not execute is_squad_member';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL; -- Expected
    END;

    BEGIN
        PERFORM public.is_squad_admin('rls-squad-a');
        RAISE EXCEPTION 'FAIL: anon should not execute is_squad_admin';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL; -- Expected
    END;
END $$;

RESET ROLE;

-- ----------------------------------------------------------------------------
-- 3. Authenticated User A Admin (Squad A): reads Squad A, NOT Squad B; writes
--    Squad A settings & decides Squad A pending approval; cannot decide expired
-- ----------------------------------------------------------------------------
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1","role":"authenticated"}', true);
SELECT set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1', true);

DO $$
DECLARE
    cnt INT;
    updated_rows INT;
BEGIN
    -- Reads Squad A only, zero from Squad B
    SELECT count(*) INTO cnt FROM public.squad_agent_settings WHERE squad_id = 'rls-squad-a';
    IF cnt <> 1 THEN RAISE EXCEPTION 'FAIL: User A should read 1 Squad A setting, got %', cnt; END IF;
    SELECT count(*) INTO cnt FROM public.squad_agent_settings WHERE squad_id = 'rls-squad-b';
    IF cnt <> 0 THEN RAISE EXCEPTION 'FAIL: Cross-squad read on squad_agent_settings: %', cnt; END IF;

    SELECT count(*) INTO cnt FROM public.agent_runs WHERE squad_id = 'rls-squad-a';
    IF cnt <> 1 THEN RAISE EXCEPTION 'FAIL: User A should read 1 Squad A run, got %', cnt; END IF;
    SELECT count(*) INTO cnt FROM public.agent_runs WHERE squad_id = 'rls-squad-b';
    IF cnt <> 0 THEN RAISE EXCEPTION 'FAIL: Cross-squad read on agent_runs: %', cnt; END IF;

    SELECT count(*) INTO cnt FROM public.agent_decision_shadow_logs WHERE squad_id = 'rls-squad-b';
    IF cnt <> 0 THEN RAISE EXCEPTION 'FAIL: Cross-squad read on shadow_logs: %', cnt; END IF;

    SELECT count(*) INTO cnt FROM public.agent_tool_calls WHERE squad_id = 'rls-squad-b';
    IF cnt <> 0 THEN RAISE EXCEPTION 'FAIL: Cross-squad read on agent_tool_calls: %', cnt; END IF;

    SELECT count(*) INTO cnt FROM public.agent_approvals WHERE squad_id = 'rls-squad-b';
    IF cnt <> 0 THEN RAISE EXCEPTION 'FAIL: Cross-squad read on agent_approvals: %', cnt; END IF;

    -- User A Admin updates Squad A settings
    UPDATE public.squad_agent_settings
    SET chattiness = 'proactive', updated_by = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1'
    WHERE squad_id = 'rls-squad-a' AND agent_id = 'tech-lead';
    GET DIAGNOSTICS updated_rows = ROW_COUNT;
    IF updated_rows <> 1 THEN RAISE EXCEPTION 'FAIL: Squad A admin could not update settings'; END IF;

    -- User A Admin cannot insert Squad B settings
    BEGIN
        INSERT INTO public.squad_agent_settings (squad_id, agent_id, enabled)
        VALUES ('rls-squad-b', 'tech-lead', false);
        RAISE EXCEPTION 'FAIL: Cross-squad settings insert succeeded';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL; -- Expected RLS violation
    END;

    -- User A Admin cannot spoof approver_user_id
    BEGIN
        UPDATE public.agent_approvals
        SET status = 'approved',
            approver_user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2',
            decided_at = now()
        WHERE id = '33333333-3333-3333-3333-333333333333';
        RAISE EXCEPTION 'FAIL: Spoofed approver_user_id should fail WITH CHECK';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL; -- Expected
    END;

    -- User A Admin cannot approve an expired approval
    UPDATE public.agent_approvals
    SET status = 'approved',
        approver_user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1',
        decided_at = now()
    WHERE id = '44444444-4444-4444-4444-444444444444';
    GET DIAGNOSTICS updated_rows = ROW_COUNT;
    IF updated_rows <> 0 THEN RAISE EXCEPTION 'FAIL: Expired approval should not be updatable'; END IF;

    -- User A Admin approves valid pending Squad A approval
    UPDATE public.agent_approvals
    SET status = 'approved',
        approver_user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1',
        decided_at = now(),
        decision_note = 'Approved for incident triage'
    WHERE id = '33333333-3333-3333-3333-333333333333';
    GET DIAGNOSTICS updated_rows = ROW_COUNT;
    IF updated_rows <> 1 THEN RAISE EXCEPTION 'FAIL: Squad A admin failed to approve pending request'; END IF;

    -- Cannot re-decide an already-approved row
    UPDATE public.agent_approvals
    SET status = 'rejected',
        approver_user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1',
        decided_at = now()
    WHERE id = '33333333-3333-3333-3333-333333333333';
    GET DIAGNOSTICS updated_rows = ROW_COUNT;
    IF updated_rows <> 0 THEN RAISE EXCEPTION 'FAIL: Already-decided approval should not be re-decidable'; END IF;

    -- User A Admin inserts own feedback on Squad A agent message
    INSERT INTO public.agent_feedback (message_id, squad_id, user_id, agent_id, rating, reason)
    VALUES ('rls-msg-a-agent', 'rls-squad-a', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1', 'tech-lead', 'up', 'Accurate');
END $$;

RESET ROLE;

-- ----------------------------------------------------------------------------
-- 4. Authenticated User A Member (non-admin in Squad A):
--    Can read Squad A rows; CANNOT change settings or decide approvals;
--    can write ONLY own feedback on Squad A agent messages
-- ----------------------------------------------------------------------------
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2","role":"authenticated"}', true);
SELECT set_config('request.jwt.claim.sub', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2', true);

DO $$
DECLARE
    cnt INT;
    affected INT;
BEGIN
    SELECT count(*) INTO cnt FROM public.agent_runs WHERE squad_id = 'rls-squad-a';
    IF cnt <> 1 THEN RAISE EXCEPTION 'FAIL: Squad A member should read Squad A runs'; END IF;

    -- Non-admin cannot update squad_agent_settings
    UPDATE public.squad_agent_settings SET enabled = false WHERE squad_id = 'rls-squad-a';
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 0 THEN RAISE EXCEPTION 'FAIL: Non-admin member updated squad_agent_settings'; END IF;

    -- Non-admin cannot decide Squad A approval (create a fresh pending check target via Squad B or test existing rows)
    UPDATE public.agent_approvals
    SET status = 'rejected',
        approver_user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2',
        decided_at = now()
    WHERE squad_id = 'rls-squad-a';
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 0 THEN RAISE EXCEPTION 'FAIL: Non-admin member decided agent_approvals'; END IF;

    -- Non-admin cannot tamper with User A Admin's feedback
    UPDATE public.agent_feedback SET rating = 'down'
    WHERE message_id = 'rls-msg-a-agent' AND user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1';
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 0 THEN RAISE EXCEPTION 'FAIL: Member updated another user feedback row'; END IF;

    DELETE FROM public.agent_feedback
    WHERE message_id = 'rls-msg-a-agent' AND user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1';
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 0 THEN RAISE EXCEPTION 'FAIL: Member deleted another user feedback row'; END IF;

    -- Cannot spoof user_id on INSERT
    BEGIN
        INSERT INTO public.agent_feedback (message_id, squad_id, user_id, agent_id, rating)
        VALUES ('rls-msg-a-agent', 'rls-squad-a', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa1', 'tech-lead', 'dismiss');
        RAISE EXCEPTION 'FAIL: Feedback user_id spoofing succeeded';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL; -- Expected
    END;

    -- Cannot rate a non-agent (human) message
    BEGIN
        INSERT INTO public.agent_feedback (message_id, squad_id, user_id, agent_id, rating)
        VALUES ('rls-msg-a-human', 'rls-squad-a', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2', 'tech-lead', 'up');
        RAISE EXCEPTION 'FAIL: Feedback on human message should be rejected';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL; -- Expected
    END;

    -- Can insert, update, and delete own feedback on Squad A agent message
    INSERT INTO public.agent_feedback (message_id, squad_id, user_id, agent_id, rating)
    VALUES ('rls-msg-a-agent', 'rls-squad-a', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2', 'tech-lead', 'up');

    UPDATE public.agent_feedback
    SET rating = 'down', reason = 'Missed rollback note'
    WHERE message_id = 'rls-msg-a-agent' AND user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2';
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 1 THEN RAISE EXCEPTION 'FAIL: Member could not update own feedback'; END IF;

    DELETE FROM public.agent_feedback
    WHERE message_id = 'rls-msg-a-agent' AND user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaa2';
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 1 THEN RAISE EXCEPTION 'FAIL: Member could not delete own feedback'; END IF;
END $$;

RESET ROLE;

-- ----------------------------------------------------------------------------
-- 5. Authenticated User B Admin (Squad B): zero visibility into Squad A
-- ----------------------------------------------------------------------------
SET LOCAL ROLE authenticated;
SELECT set_config('request.jwt.claims', '{"sub":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1","role":"authenticated"}', true);
SELECT set_config('request.jwt.claim.sub', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1', true);

DO $$
DECLARE
    cnt INT;
    affected INT;
BEGIN
    SELECT count(*) INTO cnt FROM public.squad_agent_settings WHERE squad_id = 'rls-squad-a';
    IF cnt <> 0 THEN RAISE EXCEPTION 'FAIL: User B saw Squad A settings'; END IF;

    SELECT count(*) INTO cnt FROM public.agent_runs WHERE squad_id = 'rls-squad-a';
    IF cnt <> 0 THEN RAISE EXCEPTION 'FAIL: User B saw Squad A runs'; END IF;

    SELECT count(*) INTO cnt FROM public.agent_feedback WHERE squad_id = 'rls-squad-a';
    IF cnt <> 0 THEN RAISE EXCEPTION 'FAIL: User B saw Squad A feedback'; END IF;

    -- User B cannot approve Squad A approval or insert feedback on Squad A message
    UPDATE public.agent_approvals
    SET status = 'rejected',
        approver_user_id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1',
        decided_at = now()
    WHERE squad_id = 'rls-squad-a';
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 0 THEN RAISE EXCEPTION 'FAIL: User B decided Squad A approval'; END IF;

    BEGIN
        INSERT INTO public.agent_feedback (message_id, squad_id, user_id, agent_id, rating)
        VALUES ('rls-msg-a-agent', 'rls-squad-a', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1', 'tech-lead', 'down');
        RAISE EXCEPTION 'FAIL: User B inserted feedback into Squad A';
    EXCEPTION WHEN insufficient_privilege THEN
        NULL; -- Expected
    END;

    -- User B can still read & approve Squad B's pending approval
    UPDATE public.agent_approvals
    SET status = 'approved',
        approver_user_id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbb1',
        decided_at = now()
    WHERE id = '55555555-5555-5555-5555-555555555555';
    GET DIAGNOSTICS affected = ROW_COUNT;
    IF affected <> 1 THEN RAISE EXCEPTION 'FAIL: User B admin could not approve Squad B request'; END IF;
END $$;

RESET ROLE;

-- Leave zero test artifacts behind
ROLLBACK;
