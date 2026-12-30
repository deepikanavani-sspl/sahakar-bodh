-- Replace YOUR_PROJECT with your project ID. Run one query at a time.

-- Everything one person did today (change the email)
SELECT time_ist, action, question, outcome, detail
FROM `YOUR_PROJECT.sahakar_bodh_logs.user_timeline`
WHERE user_email = 'name@sahakarsarathi.co.in'
  AND DATE(time_ist) = CURRENT_DATE('Asia/Kolkata')
ORDER BY time_ist;

-- Usage per person over the last 7 days
SELECT *
FROM `YOUR_PROJECT.sahakar_bodh_logs.user_daily`
WHERE day_ist >= DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 7 DAY)
ORDER BY day_ist DESC, questions DESC;

-- The latest logins and how each one ended
SELECT *
FROM `YOUR_PROJECT.sahakar_bodh_logs.login_sessions`
ORDER BY login_time DESC
LIMIT 100;

-- Refused logins and other warning signs
SELECT event_time_ist, event_type, detail, ip_hash
FROM `YOUR_PROJECT.sahakar_bodh_logs.user_activity`
WHERE event_type IN ('login_denied', 'login_failed', 'access_removed', 'rate_limited')
ORDER BY event_time DESC
LIMIT 100;
