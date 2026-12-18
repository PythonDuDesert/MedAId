-- MedAId - MySQL schema (MySQL 8+)
-- The app creates these tables automatically; this file is for reference / phpMyAdmin import.
-- Tables used only by the mobile app (alert_events, refresh_tokens, invites, profiles, positions)
-- and the newer columns are not listed here: see app/db.py, they are created on startup.

CREATE DATABASE IF NOT EXISTS medaid CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE medaid;

-- F11 / F15: accounts and roles
CREATE TABLE users (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  email         VARCHAR(255) NOT NULL UNIQUE,
  password_hash VARCHAR(255) NOT NULL,              -- PBKDF2-SHA256 hash, never plain text (T9)
  role          ENUM('user','caregiver','admin') NOT NULL DEFAULT 'user',
  name          VARCHAR(100) NULL,
  active        BOOLEAN NOT NULL DEFAULT TRUE,      -- deactivated accounts cannot sign in
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Signed-in browsers. The cookie holds a random token; only its SHA-256 is stored.
CREATE TABLE sessions (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  token_hash  CHAR(64) NOT NULL UNIQUE,
  user_id     INT NOT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at  DATETIME NOT NULL,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- One row per bracelet. The token is hashed like a password.
CREATE TABLE devices (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  device_uid  VARCHAR(64) NOT NULL UNIQUE,          -- e.g. "bracelet-01"
  token_hash  CHAR(64) NOT NULL,                    -- SHA-256 of the device token
  owner_id    INT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE SET NULL
);

-- F10: timestamped measures sent by the bracelet
CREATE TABLE measures (
  id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  device_id   INT NOT NULL,
  t           DATETIME(3) NOT NULL,                 -- measure time (device clock, UTC)
  bpm         SMALLINT NULL,
  angle       FLOAT NULL,
  acc         FLOAT NULL,                           -- in g
  alerte      BOOLEAN NOT NULL DEFAULT FALSE,
  received_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),  -- used for P5 latency test
  FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE,
  INDEX idx_device_time (device_id, t)
);

-- F13: alerts (sharp acceleration, extreme BPM, device-raised)
CREATE TABLE alerts (
  id           BIGINT AUTO_INCREMENT PRIMARY KEY,
  device_id    INT NOT NULL,
  measure_id   BIGINT NULL,
  type         ENUM('acc','bpm_high','bpm_low','device','ai') NOT NULL,
  value        FLOAT NULL,
  t            DATETIME(3) NOT NULL,
  acknowledged BOOLEAN NOT NULL DEFAULT FALSE,
  FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE,
  FOREIGN KEY (measure_id) REFERENCES measures(id) ON DELETE SET NULL,
  INDEX idx_alert_device_time (device_id, t)
);

-- F14 / F16: caregiver consent (user grants a caregiver access to their data)
CREATE TABLE consents (
  id           INT AUTO_INCREMENT PRIMARY KEY,
  user_id      INT NOT NULL,
  caregiver_id INT NOT NULL,
  granted_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  revoked_at   DATETIME NULL,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  FOREIGN KEY (caregiver_id) REFERENCES users(id) ON DELETE CASCADE,
  UNIQUE KEY uq_pair (user_id, caregiver_id)
);
