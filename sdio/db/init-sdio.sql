-- One MariaDB instance hosts both SDIO databases (originally two instances on
-- ports 3310 and 3311). Runs once, on first start of the sdio-db container.

CREATE DATABASE IF NOT EXISTS feddb CHARACTER SET utf8mb4;
CREATE DATABASE IF NOT EXISTS sbdb  CHARACTER SET utf8mb4;
-- second SuperBroker (profile sdio-second-domain) keeps its own schema
CREATE DATABASE IF NOT EXISTS sbdb2 CHARACTER SET utf8mb4;

-- Passwords come from the compose environment; the init wrapper (init-users.sh)
-- creates the accounts so no password is committed here.

USE feddb;
CREATE TABLE IF NOT EXISTS superbrokers (
  superbroker_id INT NOT NULL AUTO_INCREMENT,
  ip     VARCHAR(64),
  name   VARCHAR(100),
  domain VARCHAR(100),
  status VARCHAR(100) DEFAULT 'active',
  UNIQUE (ip, name),
  CONSTRAINT superbrokers_pk PRIMARY KEY (superbroker_id)
);

CREATE TABLE IF NOT EXISTS requests (
  Topic        VARCHAR(100),
  SourceDomain VARCHAR(100),
  DestDomain   VARCHAR(100),
  DestBroker   VARCHAR(100),
  DestTopic    VARCHAR(100),
  UNIQUE (Topic, DestDomain, DestBroker, DestTopic)
);

-- Channels the federation has been asked to set up, with their lifecycle.
-- Not in the original SDIO: the `requests` table was never written to. This
-- one is what Horizon and Ditto read.
CREATE TABLE IF NOT EXISTS channels (
  channel_id   VARCHAR(32) NOT NULL PRIMARY KEY,
  topic        VARCHAR(100) NOT NULL,
  src_sb       VARCHAR(100),
  dest_sb      VARCHAR(100) NOT NULL,
  dest_broker  VARCHAR(100) NOT NULL,
  dest_topic   VARCHAR(100) NOT NULL,
  requested_by VARCHAR(100),
  origin       VARCHAR(20) DEFAULT 'api',   -- api | horizon | ditto
  state        VARCHAR(20) DEFAULT 'requested', -- requested | active | paused | failed | closed
  detail       VARCHAR(255),
  created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  updated_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);
