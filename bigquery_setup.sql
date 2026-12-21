-- Replace YOUR_PROJECT with your Google Cloud project ID, then run once.
CREATE SCHEMA IF NOT EXISTS `YOUR_PROJECT.torn` OPTIONS (location = 'US');
CREATE TABLE IF NOT EXISTS `YOUR_PROJECT.torn.snapshots` (
  ts TIMESTAMP, level INT64, strength FLOAT64, defense FLOAT64, speed FLOAT64, dexterity FLOAT64, total FLOAT64,
  manual_labor INT64, intelligence INT64, endurance INT64, energy INT64, nerve INT64, nerve_max INT64, happy INT64,
  cash INT64, points INT64, bank INT64, vault INT64, networth INT64);
CREATE TABLE IF NOT EXISTS `YOUR_PROJECT.torn.market_prices` (
  ts TIMESTAMP, item_id INT64, item STRING, lowest INT64, lowest_qty INT64, market_value INT64, profit_pct FLOAT64);
