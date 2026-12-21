-- Already created in torn-tracker-518400. Kept here for reference.
CREATE SCHEMA IF NOT EXISTS `torn-tracker-518400.torn` OPTIONS (location = 'US');
CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.snapshots` (
  ts TIMESTAMP, level INT64, strength FLOAT64, defense FLOAT64, speed FLOAT64, dexterity FLOAT64, total FLOAT64,
  manual_labor INT64, intelligence INT64, endurance INT64, energy INT64, nerve INT64, nerve_max INT64, happy INT64,
  cash INT64, points INT64, bank INT64, vault INT64, networth INT64)
PARTITION BY DATE(ts);
CREATE TABLE IF NOT EXISTS `torn-tracker-518400.torn.market_prices` (
  ts TIMESTAMP, item_id INT64, item STRING, lowest INT64, lowest_qty INT64, market_value INT64, profit_pct FLOAT64)
PARTITION BY DATE(ts);
