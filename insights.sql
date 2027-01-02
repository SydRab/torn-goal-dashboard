-- Insight layer: views over the raw tables. Re-run this file any time; every statement is idempotent.
-- Raw tables (log, snapshots, market_prices, item_values) are written by the server. Views hold all the logic,
-- so changing a definition never needs a redeploy.

ALTER TABLE `torn-tracker-518400.torn.snapshots`
  ADD COLUMN IF NOT EXISTS energy_max INT64,
  ADD COLUMN IF NOT EXISTS happy_max INT64;

-- Daily market value of every Torn item (from torn/?selections=items), loaded once a day.
CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.item_values` (
  day DATE, item_id INT64, name STRING, type STRING, market_value INT64)
PARTITION BY day;

-- Latest known value per item, with a same-day lookup helper.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.item_value_latest` AS
SELECT item_id, ANY_VALUE(name) name, ARRAY_AGG(market_value ORDER BY day DESC LIMIT 1)[OFFSET(0)] market_value
FROM `torn-tracker-518400.torn.item_values` WHERE market_value > 0
GROUP BY item_id;

-- ONE ROW = ONE NERVE-SPENDING CRIME ATTEMPT (log rows with a nerve cost).
-- Item drops are valued at today's market value; skill = that crime's skill level at the time.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.crime_attempts` AS
WITH a AS (
  SELECT ts, log_id,
    JSON_VALUE(data, '$.crime_action') action,
    CAST(JSON_VALUE(data, '$.nerve') AS INT64) nerve,
    title LIKE '%fail%' failed,
    title LIKE '%critical%' critical,
    IFNULL(CAST(JSON_VALUE(data, '$.money_gained') AS INT64), 0) cash,
    REGEXP_EXTRACT_ALL(IFNULL(JSON_QUERY(data, '$.items_gained'), ''), r'"\d+":\s*\d+') pairs
  FROM `torn-tracker-518400.torn.log_clean`
  WHERE category = 'Crimes' AND JSON_VALUE(data, '$.nerve') IS NOT NULL
), named AS (
  SELECT *, CASE
      WHEN REGEXP_CONTAINS(action, r'DVD') THEN 'bootlegging'
      WHEN REGEXP_CONTAINS(action, r'^searching') THEN 'search for cash'
      WHEN REGEXP_CONTAINS(action, r'graffiti') THEN 'graffiti'
      WHEN REGEXP_CONTAINS(action, r'^shoplifting') THEN 'shoplifting'
      WHEN REGEXP_CONTAINS(action, r'^pickpocketing') THEN 'pickpocketing'
      WHEN REGEXP_CONTAINS(action, r'skimmer|card details') THEN 'skimming'
      WHEN REGEXP_CONTAINS(action, r'password') THEN 'cracking'
      WHEN REGEXP_CONTAINS(action, r'Cornhole|Find the Lady|audience|Shell|hustl') THEN 'hustling'
      WHEN REGEXP_CONTAINS(action, r'burglary|casing|scouting|breaking') THEN 'burglary'
      ELSE action END crime
  FROM a
), valued AS (
  SELECT n.ts, n.log_id, n.crime, n.action, n.nerve, n.failed, n.critical, n.cash,
    IFNULL(SUM(CAST(REGEXP_EXTRACT(p, r':\s*(\d+)') AS INT64) * v.market_value), 0) item_value,
    LOGICAL_OR(p IS NOT NULL AND v.market_value IS NULL) has_unpriced_items
  FROM named n
  LEFT JOIN UNNEST(n.pairs) p
  LEFT JOIN `torn-tracker-518400.torn.item_value_latest` v
    ON v.item_id = CAST(REGEXP_EXTRACT(p, r'"(\d+)"') AS INT64)
  GROUP BY 1, 2, 3, 4, 5, 6, 7, 8
), events AS (
  SELECT ts, crime, NULL skill, log_id, action, nerve, failed, critical, cash, item_value, has_unpriced_items, 1 is_attempt FROM valued
  UNION ALL
  SELECT ts, JSON_VALUE(data, '$.crime'), CAST(JSON_VALUE(data, '$.skill_level') AS INT64), NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 0
  FROM `torn-tracker-518400.torn.log_clean` WHERE title LIKE 'Crime skill level%'
)
SELECT ts, log_id, crime, action, nerve, failed, critical, cash, item_value, cash + item_value total_value, has_unpriced_items,
  IFNULL(LAST_VALUE(skill IGNORE NULLS) OVER (PARTITION BY crime ORDER BY ts, is_attempt ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 1) skill
FROM events WHERE TRUE QUALIFY is_attempt = 1;

-- TRUE PROFIT PER NERVE, last 14 days, per crime and per action.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.profit_per_nerve` AS
SELECT crime, action, COUNT(*) attempts, SUM(nerve) nerve,
  ROUND(100 * COUNTIF(NOT failed) / COUNT(*), 1) success_pct, COUNTIF(critical) critical_fails,
  SUM(cash) cash, SUM(item_value) item_value, SUM(total_value) total_value,
  ROUND(SUM(total_value) / SUM(nerve)) value_per_nerve, MAX(skill) skill_now,
  COUNTIF(has_unpriced_items) attempts_with_unpriced_items
FROM `torn-tracker-518400.torn.crime_attempts`
WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 14 DAY)
GROUP BY crime, action;

-- SKILL CURVE: how success and value change with skill level, per crime (5-level buckets).
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.skill_curve` AS
SELECT crime, DIV(skill, 5) * 5 skill_from, COUNT(*) attempts,
  ROUND(100 * COUNTIF(NOT failed) / COUNT(*), 1) success_pct,
  ROUND(SUM(total_value) / SUM(nerve)) value_per_nerve
FROM `torn-tracker-518400.torn.crime_attempts`
GROUP BY crime, skill_from;

-- ONE ROW = ONE GYM SESSION, with happy and happy max from the last snapshot before it (within 15 min).
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.gym_sessions` AS
WITH t AS (
  SELECT ts, REGEXP_EXTRACT(title, r'Gym train (\w+)') stat,
    CAST(JSON_VALUE(data, '$.gym') AS INT64) gym,
    CAST(JSON_VALUE(data, '$.energy_used') AS INT64) energy,
    CAST(JSON_VALUE(data, '$.happy_used') AS INT64) happy_used,
    COALESCE(CAST(JSON_VALUE(data, '$.strength_increased') AS FLOAT64), CAST(JSON_VALUE(data, '$.defense_increased') AS FLOAT64),
             CAST(JSON_VALUE(data, '$.speed_increased') AS FLOAT64), CAST(JSON_VALUE(data, '$.dexterity_increased') AS FLOAT64)) gain,
    COALESCE(CAST(JSON_VALUE(data, '$.strength_before') AS FLOAT64), CAST(JSON_VALUE(data, '$.defense_before') AS FLOAT64),
             CAST(JSON_VALUE(data, '$.speed_before') AS FLOAT64), CAST(JSON_VALUE(data, '$.dexterity_before') AS FLOAT64)) stat_before
  FROM `torn-tracker-518400.torn.log_clean` WHERE title LIKE 'Gym train%'
), ev AS (
  SELECT ts, stat, gym, energy, happy_used, gain, stat_before, NULL happy, NULL happy_max, CAST(NULL AS TIMESTAMP) snap_ts, 1 is_train FROM t
  UNION ALL
  SELECT ts, NULL, NULL, NULL, NULL, NULL, NULL, happy, happy_max, ts, 0 FROM `torn-tracker-518400.torn.snapshots`
), j AS (
  SELECT *,
    LAST_VALUE(happy IGNORE NULLS) OVER w snap_happy,
    LAST_VALUE(happy_max IGNORE NULLS) OVER w snap_happy_max,
    LAST_VALUE(snap_ts IGNORE NULLS) OVER w last_snap
  FROM ev WINDOW w AS (ORDER BY ts, is_train ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
)
SELECT ts, stat, gym, energy, happy_used, gain, stat_before, ROUND(gain / energy, 4) gain_per_energy,
  IF(TIMESTAMP_DIFF(ts, last_snap, MINUTE) <= 15, snap_happy, NULL) happy_before,
  IF(TIMESTAMP_DIFF(ts, last_snap, MINUTE) <= 15, snap_happy_max, NULL) happy_max,
  CASE WHEN last_snap IS NULL OR TIMESTAMP_DIFF(ts, last_snap, MINUTE) > 15 OR snap_happy IS NULL OR snap_happy_max IS NULL THEN 'unknown'
       WHEN snap_happy > snap_happy_max * 1.5 THEN 'happy jump'
       WHEN snap_happy > snap_happy_max THEN 'above max'
       ELSE 'normal' END happy_state
FROM j WHERE is_train = 1;

-- GYM EFFICIENCY: gain per energy by stat, gym and happy state.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.gym_efficiency` AS
SELECT stat, gym, happy_state, COUNT(*) sessions, SUM(energy) energy, ROUND(SUM(gain), 1) gain,
  ROUND(SUM(gain) / SUM(energy), 4) gain_per_energy, MIN(ts) first_ts, MAX(ts) last_ts
FROM `torn-tracker-518400.torn.gym_sessions`
GROUP BY stat, gym, happy_state;

-- WASTED REGEN per IST day, from 5-minute snapshots.
-- Regen: energy 5 per 15 min (20/h), or per 10 min (30/h) when energy max is 150 (donator); nerve 1 per 5 min (12/h).
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.wasted_regen` AS
WITH s AS (
  SELECT ts, energy, energy_max, nerve, nerve_max,
    LEAST(TIMESTAMP_DIFF(LEAD(ts) OVER (ORDER BY ts), ts, SECOND), 900) / 3600 hours
  FROM `torn-tracker-518400.torn.snapshots`
)
SELECT DATE(ts, 'Asia/Kolkata') day,
  ROUND(SUM(IF(energy_max IS NOT NULL AND energy >= energy_max, hours, 0)), 1) energy_full_hours,
  ROUND(SUM(IF(energy_max IS NOT NULL AND energy >= energy_max, hours * IF(energy_max >= 150, 30, 20), 0))) energy_wasted,
  ROUND(SUM(IF(nerve >= nerve_max, hours, 0)), 1) nerve_full_hours,
  ROUND(SUM(IF(nerve >= nerve_max, hours * 12, 0))) nerve_wasted,
  ROUND(SUM(hours), 1) hours_tracked
FROM s WHERE hours IS NOT NULL
GROUP BY day;

-- MARKET EDGE: your item market trades against market value (same-day value if known, else latest).
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.market_edge` AS
WITH tr AS (
  SELECT ts, IF(title = 'Item market sell', 'sell', 'buy') side,
    CAST(JSON_VALUE(data, '$.items[0].id') AS INT64) item_id,
    CAST(JSON_VALUE(data, '$.items[0].qty') AS INT64) qty,
    CAST(JSON_VALUE(data, '$.cost_each') AS INT64) price_each,
    CAST(JSON_VALUE(data, '$.cost_total') AS INT64) total
  FROM `torn-tracker-518400.torn.log_clean` WHERE title IN ('Item market sell', 'Item market buy')
)
SELECT tr.*, COALESCE(d.name, l.name) item, COALESCE(d.market_value, l.market_value) market_value,
  ROUND(100 * (tr.price_each / NULLIF(COALESCE(d.market_value, l.market_value), 0) - 1), 1) pct_vs_value,
  d.market_value IS NULL value_is_latest_not_same_day
FROM tr
LEFT JOIN `torn-tracker-518400.torn.item_values` d ON d.item_id = tr.item_id AND d.day = DATE(tr.ts)
LEFT JOIN `torn-tracker-518400.torn.item_value_latest` l ON l.item_id = tr.item_id;

-- MARKET BANDS: each watchlist item against its own last 7 days of 30-minute scans.
-- low band = cheapest 20% of scans (p20), high band = priciest 20% (p80). depth = units within 2% of the lowest price.
ALTER TABLE `torn-tracker-518400.torn.market_prices` ADD COLUMN IF NOT EXISTS depth_qty INT64;

CREATE OR REPLACE VIEW `torn-tracker-518400.torn.market_bands` AS
WITH r AS (
  SELECT * FROM `torn-tracker-518400.torn.market_prices`
  WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY) AND lowest IS NOT NULL
), hours AS (
  SELECT item_id, EXTRACT(HOUR FROM ts AT TIME ZONE 'Asia/Kolkata') h, APPROX_QUANTILES(lowest, 2)[OFFSET(1)] med
  FROM r GROUP BY 1, 2
), cheap AS (
  SELECT item_id, ARRAY_AGG(h ORDER BY med LIMIT 1)[OFFSET(0)] cheap_hour FROM hours GROUP BY 1
)
SELECT r.item_id, ANY_VALUE(r.item) item, COUNT(*) n,
  APPROX_QUANTILES(r.lowest, 10)[OFFSET(2)] p20, APPROX_QUANTILES(r.lowest, 10)[OFFSET(5)] p50,
  APPROX_QUANTILES(r.lowest, 10)[OFFSET(8)] p80, MIN(r.lowest) min7,
  ARRAY_AGG(STRUCT(r.ts AS ts, r.lowest AS low, IFNULL(r.depth_qty, r.lowest_qty) AS depth, r.market_value AS mv) ORDER BY r.ts DESC LIMIT 1)[OFFSET(0)].*,
  IF(TIMESTAMP_DIFF(MAX(r.ts), MIN(r.ts), HOUR) >= 72, ANY_VALUE(c.cheap_hour), NULL) cheap_hour
FROM r LEFT JOIN cheap c USING (item_id)
GROUP BY r.item_id;

-- GOALS: daily actuals per IST day, compared with targets by the server (targets live in config.json, editable).
-- travel_profit = abroad purchases at that day's market value minus what you paid, minus travel fees (profit on paper until sold).
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.goals_daily` AS
WITH days AS (
  SELECT day FROM UNNEST(GENERATE_DATE_ARRAY(DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY), CURRENT_DATE('Asia/Kolkata'))) day
), c_nerve AS (
  SELECT DATE(ts, 'Asia/Kolkata') day, SUM(nerve) nerve FROM `torn-tracker-518400.torn.crime_attempts` GROUP BY 1
), c_gym AS (
  SELECT DATE(ts, 'Asia/Kolkata') day, SUM(energy) energy, ROUND(SUM(gain), 1) stats_gained FROM `torn-tracker-518400.torn.gym_sessions` GROUP BY 1
), c_xan AS (
  SELECT DATE(ts, 'Asia/Kolkata') day, COUNT(*) xanax FROM `torn-tracker-518400.torn.log_clean` WHERE title = 'Item use xanax' GROUP BY 1
), c_buys AS (
  SELECT DATE(b.ts, 'Asia/Kolkata') day,
    -- 0.95: the item market keeps 5% of every sale
    SUM(CAST(JSON_VALUE(b.data, '$.quantity') AS INT64) * (0.95 * COALESCE(d.market_value, l.market_value) - CAST(JSON_VALUE(b.data, '$.cost_each') AS INT64))) gross,
    SUM(CAST(JSON_VALUE(b.data, '$.cost_total') AS INT64)) spent
  FROM `torn-tracker-518400.torn.log_clean` b
  LEFT JOIN `torn-tracker-518400.torn.item_values` d ON d.item_id = CAST(JSON_VALUE(b.data, '$.item') AS INT64) AND d.day = DATE(b.ts)
  LEFT JOIN `torn-tracker-518400.torn.item_value_latest` l ON l.item_id = CAST(JSON_VALUE(b.data, '$.item') AS INT64)
  WHERE b.title = 'Item abroad buy' GROUP BY 1
), c_fees AS (
  SELECT DATE(ts, 'Asia/Kolkata') day, SUM(CAST(JSON_VALUE(data, '$.cost') AS INT64)) fee, COUNTIF(TRUE) trips
  FROM `torn-tracker-518400.torn.log_clean` WHERE title = 'Travel fee' GROUP BY 1
), c_jump AS (  -- a jump = Ecstasy followed by at least 50 energy in the gym within 30 minutes
  SELECT DATE(ts, 'Asia/Kolkata') day, COUNT(*) jumps FROM (
    SELECT e.ts FROM `torn-tracker-518400.torn.log_clean` e
    JOIN `torn-tracker-518400.torn.gym_sessions` g ON g.ts BETWEEN e.ts AND TIMESTAMP_ADD(e.ts, INTERVAL 30 MINUTE)
    WHERE e.title = 'Item use ecstasy' GROUP BY e.ts HAVING SUM(g.energy) >= 50) GROUP BY 1
)
SELECT day, IFNULL(nerve, 0) nerve, IFNULL(energy, 0) energy, IFNULL(stats_gained, 0) stats_gained, IFNULL(xanax, 0) xanax,
  CAST(ROUND(IFNULL(gross, 0) - IFNULL(fee, 0)) AS INT64) travel_profit, IFNULL(trips, 0) trips, IFNULL(spent, 0) travel_spent,
  IFNULL(jumps, 0) jumps
FROM days LEFT JOIN c_nerve USING (day) LEFT JOIN c_gym USING (day) LEFT JOIN c_xan USING (day)
LEFT JOIN c_buys USING (day) LEFT JOIN c_fees USING (day) LEFT JOIN c_jump USING (day);

-- Current crime skill per crime (last level change in the log) and its level 7 days ago, for pace.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.crime_skills` AS
WITH e AS (
  SELECT ts, JSON_VALUE(data, '$.crime') crime, CAST(JSON_VALUE(data, '$.skill_level') AS INT64) lvl
  FROM `torn-tracker-518400.torn.log_clean` WHERE title LIKE 'Crime skill level%'
)
SELECT crime, ARRAY_AGG(lvl ORDER BY ts DESC LIMIT 1)[OFFSET(0)] skill,
  IFNULL(ARRAY_AGG(IF(ts <= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY), lvl, NULL) IGNORE NULLS ORDER BY ts DESC LIMIT 1)[SAFE_OFFSET(0)], 1) skill_7d_ago,
  MAX(ts) last_change
FROM e GROUP BY crime;

-- OC status history (written by the tracker when it changes).
CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.oc_status` (
  ts TIMESTAMP, in_oc BOOL, oc_id INT64, name STRING, difficulty INT64, status STRING,
  ready_at TIMESTAMP, position STRING, pass_rate INT64)
PARTITION BY DATE(ts);

-- TRAVEL: abroad stock history (YATA, every 5 min, every 30 before January 2027) and your own flight profile from the log.
CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.abroad_stock` (
  ts TIMESTAMP, country STRING, item_id INT64, item STRING, qty INT64, cost INT64, yata_update TIMESTAMP)
PARTITION BY DATE(ts);

-- How fast each abroad item sells out: units bought per minute over the last 6 hours (restocks ignored).
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.abroad_sell_rate` AS
WITH s AS (
  SELECT country, item_id, ts, qty, LAG(qty) OVER (PARTITION BY country, item_id ORDER BY ts) prev_qty,
    TIMESTAMP_DIFF(ts, LAG(ts) OVER (PARTITION BY country, item_id ORDER BY ts), SECOND) / 60 mins
  FROM `torn-tracker-518400.torn.abroad_stock` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 6 HOUR)
)
SELECT country, item_id, SUM(prev_qty - qty) sold, SUM(mins) mins, SAFE_DIVIDE(SUM(prev_qty - qty), SUM(mins)) per_min
FROM s WHERE prev_qty > 0 AND qty <= prev_qty GROUP BY 1, 2;  -- only while there was something to buy, or the pace looks too slow

-- Each time an abroad item sold out (up = false) or came back (up = true, 20+ units) in the last 14 days.
-- The moment is the midpoint between the two checks around it; gap_min says how far apart those were. server/restock.py reads this.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.abroad_switches` AS
WITH s AS (
  SELECT country, item_id, item, ts, qty >= 20 up, LAG(qty >= 20) OVER w prev_up, LAG(ts) OVER w prev_ts
  FROM `torn-tracker-518400.torn.abroad_stock` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 14 DAY)
  WINDOW w AS (PARTITION BY country, item_id ORDER BY ts)
)
SELECT country, item_id, item, up, DIV(UNIX_SECONDS(prev_ts) + UNIX_SECONDS(ts), 2) switched, TIMESTAMP_DIFF(ts, prev_ts, SECOND) / 60 gap_min
FROM s WHERE up != prev_up;

-- Your real one-way flight times (seconds), ticket costs and carrying capacity, from Travel log entries.
-- Torn country ids: 2 Mexico, 3 Hawaii, 4 South Africa, 5 Japan, 6 China, 7 Argentina, 8 Switzerland, 9 Canada, 10 UK, 11 UAE, 12 Cayman.
-- Island flights (any method but 'standard') are kept apart, so times and capacity return to normal when a rental ends.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.travel_profile` AS
WITH d AS (
  SELECT ts, CAST(JSON_VALUE(data, '$.origin') AS INT64) origin, CAST(JSON_VALUE(data, '$.destination') AS INT64) dest,
    CAST(JSON_VALUE(data, '$.duration') AS INT64) secs, JSON_VALUE(data, '$.travel_method') method
  FROM `torn-tracker-518400.torn.log_clean` WHERE title = 'Travel depart' AND ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY)
), f AS (
  SELECT ts, CAST(JSON_VALUE(data, '$.cost') AS INT64) fee FROM `torn-tracker-518400.torn.log_clean` WHERE title = 'Travel fee'
), buys AS (  -- each purchase with the method of the flight that took you there
  SELECT CAST(JSON_VALUE(l.data, '$.quantity') AS INT64) qty, ARRAY_AGG(d.method ORDER BY d.ts DESC LIMIT 1)[OFFSET(0)] method
  FROM `torn-tracker-518400.torn.log_clean` l JOIN d ON d.ts <= l.ts
  WHERE l.title = 'Item abroad buy' AND l.ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 14 DAY) GROUP BY l.ts, qty
)
SELECT IF(d.origin = 1, d.dest, d.origin) country_id,
  APPROX_QUANTILES(IF(d.origin = 1 AND d.method = 'standard', d.secs, NULL), 2 IGNORE NULLS)[SAFE_OFFSET(1)] out_secs,
  APPROX_QUANTILES(IF(d.origin != 1 AND d.method = 'standard', d.secs, NULL), 2 IGNORE NULLS)[SAFE_OFFSET(1)] back_secs,
  APPROX_QUANTILES(f.fee, 2 IGNORE NULLS)[SAFE_OFFSET(1)] fee,
  (SELECT MAX(qty) FROM buys WHERE method = 'standard') capacity_seen,
  APPROX_QUANTILES(IF(d.origin = 1 AND d.method != 'standard', d.secs, NULL), 2 IGNORE NULLS)[SAFE_OFFSET(1)] air_out_secs,
  APPROX_QUANTILES(IF(d.origin != 1 AND d.method != 'standard', d.secs, NULL), 2 IGNORE NULLS)[SAFE_OFFSET(1)] air_back_secs
FROM d LEFT JOIN f ON f.ts = d.ts AND d.origin = 1
GROUP BY 1;

-- How often each abroad item had 20+ units over the last 3 days, and the average wait for that if you landed at a random time.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.abroad_availability` AS
WITH s AS (
  SELECT country, item_id, TIMESTAMP_SECONDS(DIV(UNIX_SECONDS(ts), 300) * 300) t, MAX(qty) qty
  FROM `torn-tracker-518400.torn.abroad_stock` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 72 HOUR) GROUP BY 1, 2, 3
), w AS (
  SELECT *, TIMESTAMP_DIFF(MIN(IF(qty >= 20, t, NULL)) OVER (PARTITION BY country, item_id ORDER BY t
    ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING), t, MINUTE) wait FROM s
)
SELECT country, item_id, COUNTIF(qty >= 20) / COUNT(*) in_stock, AVG(wait) avg_wait, ANY_VALUE(v.type) type
FROM w LEFT JOIN (SELECT item_id, ANY_VALUE(type) type FROM `torn-tracker-518400.torn.item_values` GROUP BY 1) v USING (item_id)
GROUP BY 1, 2;

-- FORUM: hourly thread lists and the text of posts the tracker has read.
CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.forum_threads` (
  ts TIMESTAMP, forum_id INT64, thread_id INT64, title STRING, author STRING, author_id INT64,
  posts INT64, views INT64, rating INT64, created_at TIMESTAMP, last_post_at TIMESTAMP)
PARTITION BY DATE(ts);

CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.forum_posts` (
  ts TIMESTAMP, forum_id INT64, thread_id INT64, post_id INT64, author STRING, author_id INT64,
  is_topic BOOL, likes INT64, dislikes INT64, created_at TIMESTAMP, content STRING)
PARTITION BY DATE(ts);

-- New replies per thread over the last 24 hours. Until there is a day of history, older threads get their
-- lifetime average per day instead (estimated = TRUE).
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.forum_trending` AS
WITH s AS (
  SELECT *, TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR) day_ago
  FROM `torn-tracker-518400.torn.forum_threads` WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 48 HOUR)
), t AS (
  SELECT thread_id, ANY_VALUE(day_ago) day_ago,
    ARRAY_AGG(STRUCT(ts, forum_id, title, author, posts, views, rating, created_at, last_post_at) ORDER BY ts DESC LIMIT 1)[OFFSET(0)] cur,
    ARRAY_AGG(IF(ts <= day_ago, posts, NULL) IGNORE NULLS ORDER BY ts DESC LIMIT 1)[SAFE_OFFSET(0)] posts_day_ago,
    ARRAY_AGG(posts ORDER BY ts LIMIT 1)[OFFSET(0)] posts_first_seen
  FROM s GROUP BY thread_id
), h AS (SELECT MIN(ts) <= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 20 HOUR) has_day FROM s)
SELECT thread_id, cur.forum_id, cur.title, cur.author, cur.posts, cur.views, cur.rating, cur.created_at, cur.last_post_at,
  CASE WHEN posts_day_ago IS NOT NULL THEN cur.posts - posts_day_ago
       WHEN cur.created_at >= day_ago THEN cur.posts
       WHEN has_day THEN cur.posts - posts_first_seen
       ELSE cur.posts / GREATEST(TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), cur.created_at, HOUR) / 24, 1) END growth,
  posts_day_ago IS NULL AND IFNULL(cur.created_at < day_ago, TRUE) AND NOT has_day estimated
FROM t CROSS JOIN h WHERE cur.ts >= day_ago AND IFNULL(cur.last_post_at >= day_ago, TRUE);

-- Every known thread in Tutorials & Guides, latest numbers, and whether its text is saved in forum_posts.
CREATE OR REPLACE VIEW `torn-tracker-518400.torn.forum_guides` AS
SELECT t.* EXCEPT (ts), t.ts last_seen, p.thread_id IS NOT NULL text_read
FROM (SELECT * FROM `torn-tracker-518400.torn.forum_threads` WHERE forum_id = 61
      QUALIFY ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY ts DESC) = 1) t
LEFT JOIN (SELECT DISTINCT thread_id FROM `torn-tracker-518400.torn.forum_posts`) p USING (thread_id);

-- Opportunities picked from the saved forum posts. Each read adds one batch with a single ts; the dashboard shows the newest batch.
CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.forum_opportunities` (
  ts TIMESTAMP, rank INT64, title STRING, action STRING, why STRING, value STRING, caution STRING,
  source STRING, forum_id INT64, thread_id INT64, url STRING, expires_at TIMESTAMP);

-- Muggings and attacks abroad, read from public player statuses (server/danger.py). A sample: only players in the factions checked.
-- kind 'unread' is a status text the server didn't understand, kept so the reader can be fixed.
CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.abroad_hits` (
  ts TIMESTAMP, hit_at TIMESTAMP, country STRING, kind STRING, attacker_id INT64, description STRING, details STRING)
PARTITION BY DATE(ts);
