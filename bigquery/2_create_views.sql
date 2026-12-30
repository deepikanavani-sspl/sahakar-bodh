-- Three ready-made views on the two tables. Run this after 1_create_tables.sql.
-- Replace YOUR_PROJECT with your project ID first. Views store no data, so they need no key.

-- View 1: everything each user did, in time order.
CREATE OR REPLACE VIEW `YOUR_PROJECT.sahakar_bodh_logs.user_timeline` AS
SELECT event_time_ist AS time_ist, user_email, event_type AS action, detail,
       CAST(NULL AS STRING) AS question, CAST(NULL AS STRING) AS outcome, login_id
FROM `YOUR_PROJECT.sahakar_bodh_logs.user_activity`
UNION ALL
SELECT created_at_ist, user_email, 'question_asked', CAST(NULL AS STRING), question, outcome, login_id
FROM `YOUR_PROJECT.sahakar_bodh_logs.chat_log`;

-- View 2: one row per user per day.
CREATE OR REPLACE VIEW `YOUR_PROJECT.sahakar_bodh_logs.user_daily` AS
SELECT DATE(time_ist) AS day_ist, user_email,
       COUNTIF(action = 'login_success') AS logins,
       COUNTIF(action = 'question_asked') AS questions,
       COUNTIF(outcome LIKE 'blocked%') AS blocked_questions,
       COUNTIF(outcome = 'not-found') AS questions_without_documents,
       MIN(time_ist) AS first_seen, MAX(time_ist) AS last_seen
FROM `YOUR_PROJECT.sahakar_bodh_logs.user_timeline`
WHERE user_email != ''
GROUP BY day_ist, user_email;

-- View 3: one row per login, with how it ended. If a browser is simply closed, no end is recorded.
CREATE OR REPLACE VIEW `YOUR_PROJECT.sahakar_bodh_logs.login_sessions` AS
SELECT login_id, MAX(user_email) AS user_email,
       MIN(time_ist) AS login_time, MAX(time_ist) AS last_event,
       DATETIME_DIFF(MAX(time_ist), MIN(time_ist), MINUTE) AS minutes,
       COUNTIF(action = 'question_asked') AS questions,
       COALESCE(MAX(IF(action IN ('logout', 'session_timeout', 'session_expired', 'access_removed'), action, NULL)),
                'no logout recorded') AS ended_by
FROM `YOUR_PROJECT.sahakar_bodh_logs.user_timeline`
WHERE login_id != ''
GROUP BY login_id;
