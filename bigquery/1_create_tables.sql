-- BigQuery tables, encrypted with your own key (CMEK).
-- Before you run this, use Find and Replace on two things:
--   YOUR_PROJECT        your project ID
--   KEY_RESOURCE_NAME   your key, like projects/P/locations/asia-south1/keyRings/R/cryptoKeys/K
--                       (Security > Key Management > the key > three dots > Copy resource name;
--                       leave out any ending like /cryptoKeyVersions/1)

-- The dataset in Mumbai. Its default key also covers any table you add later.
CREATE SCHEMA IF NOT EXISTS `YOUR_PROJECT.sahakar_bodh_logs` OPTIONS (
  location = 'asia-south1',
  default_kms_key_name = 'KEY_RESOURCE_NAME'
);

-- One row per question.
CREATE TABLE IF NOT EXISTS `YOUR_PROJECT.sahakar_bodh_logs.chat_log` (
  request_id STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  created_at_ist DATETIME,
  session_id STRING,
  source STRING,
  user_email STRING,
  user_id STRING,
  login_id STRING,
  ip_hash STRING,
  country STRING,
  region STRING,
  city STRING,
  user_agent STRING,
  page_url STRING,
  referrer STRING,
  browser_language STRING,
  question STRING,
  search_query STRING,
  reply STRING,
  outcome STRING,
  sources ARRAY<STRING>,
  input_tokens INT64,
  output_tokens INT64,
  thinking_tokens INT64,
  total_tokens INT64,
  gemini_calls INT64,
  model STRING,
  corpus STRING,
  turn INT64,
  latency_ms INT64,
  error STRING
)
PARTITION BY DATE(created_at)
OPTIONS (kms_key_name = 'KEY_RESOURCE_NAME');

-- One row per event: login, logout, timeout, refused login and so on.
CREATE TABLE IF NOT EXISTS `YOUR_PROJECT.sahakar_bodh_logs.user_activity` (
  event_id STRING NOT NULL,
  event_time TIMESTAMP NOT NULL,
  event_time_ist DATETIME,
  event_type STRING NOT NULL,
  user_email STRING,
  user_id STRING,
  login_id STRING,
  detail STRING,
  ip_hash STRING,
  country STRING,
  region STRING,
  city STRING,
  user_agent STRING
)
PARTITION BY DATE(event_time)
CLUSTER BY user_email
OPTIONS (kms_key_name = 'KEY_RESOURCE_NAME');
