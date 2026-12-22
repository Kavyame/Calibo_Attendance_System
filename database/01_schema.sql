-- Calibo AI Academy attendance and leave tracking, MySQL 9.6
-- Run the whole script in Workbench. It creates missing objects without
-- deleting data. Use a migration for later changes to existing definitions.
CREATE DATABASE IF NOT EXISTS calibo_attendance
    CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE calibo_attendance;

-- 1. All three roles sign in with an email address.
CREATE TABLE IF NOT EXISTS users (
    user_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    full_name VARCHAR(150) NOT NULL,
    email VARCHAR(254) NOT NULL UNIQUE,
    mobile VARCHAR(20),
    password_hash VARCHAR(255) NOT NULL,
    user_role ENUM('ADMIN', 'TRAINER', 'LEARNER') NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CHECK (is_active IN (0, 1)),
    CHECK (CHAR_LENGTH(TRIM(full_name)) > 0),
    CHECK (CHAR_LENGTH(TRIM(email)) > 0)
) ENGINE=InnoDB;

-- 2 and 3. Profile IDs reuse the user's ID. The API checks the account role.
CREATE TABLE IF NOT EXISTS learners (
    learner_id BIGINT UNSIGNED PRIMARY KEY,
    learner_code VARCHAR(50) NOT NULL UNIQUE,
    joining_date DATE NOT NULL,
    FOREIGN KEY (learner_id) REFERENCES users(user_id)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS trainers (
    trainer_id BIGINT UNSIGNED PRIMARY KEY,
    trainer_code VARCHAR(50) NOT NULL UNIQUE,
    FOREIGN KEY (trainer_id) REFERENCES users(user_id)
) ENGINE=InnoDB;

-- 4 and 5. Several batches can study the same course.
CREATE TABLE IF NOT EXISTS courses (
    course_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    course_code VARCHAR(50) NOT NULL UNIQUE,
    course_name VARCHAR(150) NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS batches (
    batch_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    course_id BIGINT UNSIGNED NOT NULL,
    batch_name VARCHAR(150) NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE NOT NULL,
    batch_status ENUM('ACTIVE', 'COMPLETED', 'INACTIVE') NOT NULL DEFAULT 'ACTIVE',
    UNIQUE (course_id, batch_name, start_date),
    FOREIGN KEY (course_id) REFERENCES courses(course_id),
    CHECK (end_date >= start_date)
) ENGINE=InnoDB;

-- 6. Date ranges include both endpoints. A NULL end date means current.
-- On transfer, close the old row and insert the new row in one transaction.
-- The API must also reject overlapping historical date ranges.
CREATE TABLE IF NOT EXISTS learner_batches (
    enrollment_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    learner_id BIGINT UNSIGNED NOT NULL,
    batch_id BIGINT UNSIGNED NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE,
    current_learner_id BIGINT UNSIGNED GENERATED ALWAYS AS
        (CASE WHEN end_date IS NULL THEN learner_id END) STORED,
    UNIQUE (current_learner_id),
    UNIQUE (learner_id, start_date),
    UNIQUE (enrollment_id, learner_id, batch_id),
    INDEX idx_batch_roster (batch_id, start_date, end_date),
    FOREIGN KEY (learner_id) REFERENCES learners(learner_id),
    FOREIGN KEY (batch_id) REFERENCES batches(batch_id),
    CHECK (end_date IS NULL OR end_date >= start_date)
) ENGINE=InnoDB;

-- 7. A trainer may teach several batches and a batch may have co-trainers.
CREATE TABLE IF NOT EXISTS trainer_batches (
    trainer_id BIGINT UNSIGNED NOT NULL,
    batch_id BIGINT UNSIGNED NOT NULL,
    start_date DATE NOT NULL,
    end_date DATE,
    PRIMARY KEY (trainer_id, batch_id, start_date),
    FOREIGN KEY (trainer_id) REFERENCES trainers(trainer_id),
    FOREIGN KEY (batch_id) REFERENCES batches(batch_id),
    CHECK (end_date IS NULL OR end_date >= start_date)
) ENGINE=InnoDB;

-- 8. Academy-wide non-working dates.
CREATE TABLE IF NOT EXISTS holidays (
    holiday_date DATE PRIMARY KEY,
    holiday_name VARCHAR(150) NOT NULL,
    created_by BIGINT UNSIGNED NOT NULL,
    FOREIGN KEY (created_by) REFERENCES users(user_id)
) ENGINE=InnoDB;

-- 9. An application stays with the original enrollment after a transfer.
-- Half-day requests cover one date. Store an optional private file reference.
CREATE TABLE IF NOT EXISTS leave_applications (
    leave_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    enrollment_id BIGINT UNSIGNED NOT NULL,
    from_date DATE NOT NULL,
    to_date DATE NOT NULL,
    duration ENUM('FULL_DAY', 'HALF_DAY') NOT NULL,
    reason TEXT NOT NULL,
    attachment_key VARCHAR(500),
    leave_status ENUM('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')
        NOT NULL DEFAULT 'PENDING',
    submitted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    cancelled_at TIMESTAMP NULL,
    UNIQUE (leave_id, enrollment_id),
    INDEX idx_leave_dates (enrollment_id, from_date, to_date),
    INDEX idx_review_queue (leave_status, submitted_at),
    FOREIGN KEY (enrollment_id) REFERENCES learner_batches(enrollment_id),
    CHECK (to_date >= from_date),
    CHECK (duration = 'FULL_DAY' OR from_date = to_date),
    CHECK (CHAR_LENGTH(TRIM(reason)) > 0),
    CHECK ((leave_status = 'CANCELLED') = (cancelled_at IS NOT NULL))
) ENGINE=InnoDB;

-- 10. The API checks approval authority, pending status and date overlaps,
-- then writes the decision and attendance changes in one transaction.
CREATE TABLE IF NOT EXISTS leave_approvals (
    approval_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    leave_id BIGINT UNSIGNED NOT NULL UNIQUE,
    reviewed_by BIGINT UNSIGNED NOT NULL,
    decision ENUM('APPROVED', 'REJECTED') NOT NULL,
    remarks TEXT,
    reviewed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (leave_id) REFERENCES leave_applications(leave_id),
    FOREIGN KEY (reviewed_by) REFERENCES users(user_id)
) ENGINE=InnoDB;

-- 11. One row per learner, batch and date. A pending request is undecided.
-- For approved half-day leave, other_half_status records the remaining half.
-- The API checks the date, enrollment, leave duration and current decision.
CREATE TABLE IF NOT EXISTS attendance (
    attendance_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    enrollment_id BIGINT UNSIGNED NOT NULL,
    learner_id BIGINT UNSIGNED NOT NULL,
    batch_id BIGINT UNSIGNED NOT NULL,
    attendance_date DATE NOT NULL,
    attendance_status ENUM('PRESENT', 'ABSENT', 'LATE', 'ON_LEAVE', 'PENDING') NOT NULL,
    leave_id BIGINT UNSIGNED,
    other_half_status ENUM('PRESENT', 'ABSENT', 'LATE'),
    marked_by BIGINT UNSIGNED NOT NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE (learner_id, batch_id, attendance_date),
    INDEX idx_daily_report (batch_id, attendance_date),
    FOREIGN KEY (enrollment_id, learner_id, batch_id)
        REFERENCES learner_batches(enrollment_id, learner_id, batch_id),
    FOREIGN KEY (leave_id, enrollment_id)
        REFERENCES leave_applications(leave_id, enrollment_id),
    FOREIGN KEY (marked_by) REFERENCES users(user_id),
    CHECK ((attendance_status IN ('ON_LEAVE', 'PENDING')) = (leave_id IS NOT NULL)),
    CHECK (other_half_status IS NULL OR attendance_status = 'ON_LEAVE')
) ENGINE=InnoDB;

-- 12. In-app messages for learners and reviewers.
CREATE TABLE IF NOT EXISTS notifications (
    notification_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    recipient_id BIGINT UNSIGNED NOT NULL,
    leave_id BIGINT UNSIGNED,
    message VARCHAR(500) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    read_at TIMESTAMP NULL,
    INDEX idx_inbox (recipient_id, read_at, created_at),
    FOREIGN KEY (recipient_id) REFERENCES users(user_id),
    FOREIGN KEY (leave_id) REFERENCES leave_applications(leave_id)
) ENGINE=InnoDB;

-- 13. Keep the old and new values for corrections. The API sets marked_by
-- to the authenticated editor on each update, including leave approvals.
CREATE TABLE IF NOT EXISTS attendance_audit_logs (
    audit_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    attendance_id BIGINT UNSIGNED NOT NULL,
    old_status VARCHAR(20) NOT NULL,
    new_status VARCHAR(20) NOT NULL,
    old_leave_id BIGINT UNSIGNED,
    new_leave_id BIGINT UNSIGNED,
    old_other_half VARCHAR(20),
    new_other_half VARCHAR(20),
    changed_by BIGINT UNSIGNED NOT NULL,
    changed_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    FOREIGN KEY (attendance_id) REFERENCES attendance(attendance_id),
    FOREIGN KEY (changed_by) REFERENCES users(user_id)
) ENGINE=InnoDB;

CREATE TRIGGER IF NOT EXISTS log_attendance_correction
AFTER UPDATE ON attendance FOR EACH ROW
    INSERT INTO attendance_audit_logs
        (attendance_id, old_status, new_status, old_leave_id, new_leave_id,
         old_other_half, new_other_half, changed_by)
    VALUES
        (NEW.attendance_id, OLD.attendance_status, NEW.attendance_status,
         OLD.leave_id, NEW.leave_id, OLD.other_half_status, NEW.other_half_status,
         NEW.marked_by);

-- 14. Admin policies such as correction hours and past-date leave rules.
-- No unconfirmed academy policy values are seeded.
CREATE TABLE IF NOT EXISTS system_settings (
    setting_key VARCHAR(100) PRIMARY KEY,
    setting_value JSON NOT NULL,
    updated_by BIGINT UNSIGNED NOT NULL,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    FOREIGN KEY (updated_by) REFERENCES users(user_id)
) ENGINE=InnoDB;

-- Expected result after setup: 14 tables.
SHOW TABLES;
