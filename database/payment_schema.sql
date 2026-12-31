CREATE TABLE IF NOT EXISTS `autowork`.`payment_ledger_state` (
  state_id TINYINT UNSIGNED NOT NULL DEFAULT 1,
  revision BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '收款快照并发版本号',
  schema_version SMALLINT UNSIGNED NOT NULL DEFAULT 1,
  table_meta JSON NOT NULL COMMENT '最近一次设备、合同、退单及清单元数据，不含登录凭据',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (state_id),
  CONSTRAINT ck_payment_state_id CHECK (state_id = 1),
  CONSTRAINT ck_payment_state_meta CHECK (JSON_TYPE(table_meta) = 'OBJECT')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款版本和设备清单快照';

CREATE TABLE IF NOT EXISTS `autowork`.`payment_bindings` (
  binding_row BIGINT NOT NULL COMMENT '历史台账来源行号',
  club_name VARCHAR(255) NOT NULL DEFAULT '',
  venue_code VARCHAR(128) NOT NULL DEFAULT '',
  table_no VARCHAR(128) NOT NULL,
  ledger_code TEXT NOT NULL COMMENT '台账编号原值，可包含多份合同',
  sales_owner VARCHAR(255) NOT NULL DEFAULT '',
  charge_mode VARCHAR(64) NOT NULL DEFAULT '',
  ledger_state VARCHAR(64) NOT NULL DEFAULT '',
  billing_kind VARCHAR(128) NOT NULL DEFAULT '',
  previous_no VARCHAR(128) NOT NULL DEFAULT '',
  moved_from VARCHAR(128) NOT NULL DEFAULT '',
  renamed_device_id VARCHAR(64) NOT NULL DEFAULT '',
  remark TEXT NULL,
  PRIMARY KEY (binding_row),
  KEY ix_payment_binding_site (venue_code, table_no),
  KEY ix_payment_binding_no (table_no),
  KEY ix_payment_binding_club (club_name),
  CONSTRAINT ck_payment_binding_row CHECK (binding_row > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款历史台账绑定及人工改号备注';

CREATE TABLE IF NOT EXISTS `autowork`.`payment_history` (
  binding_row BIGINT NOT NULL,
  bill_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'YYYY-MM',
  raw_status TEXT NOT NULL COMMENT '支付情况表原值，保留斜杠、空串及原文',
  PRIMARY KEY (binding_row, bill_month),
  KEY ix_payment_history_month (bill_month, binding_row),
  CONSTRAINT ck_payment_history_month CHECK (bill_month REGEXP '^[1-9][0-9]{3}-(0[1-9]|1[0-2])$'),
  CONSTRAINT fk_payment_history_binding FOREIGN KEY (binding_row) REFERENCES `autowork`.`payment_bindings` (binding_row)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款历史月份原始状态';

CREATE TABLE IF NOT EXISTS `autowork`.`payment_months` (
  bill_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'YYYY-MM',
  has_snapshot TINYINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '已完成整月同步，允许零笔账单',
  has_bridge TINYINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '已保存当月合同绑定，允许零条绑定',
  synced_at DATETIME NULL COMMENT '整月账单同步时间',
  PRIMARY KEY (bill_month),
  CONSTRAINT ck_payment_period CHECK (bill_month REGEXP '^[1-9][0-9]{3}-(0[1-9]|1[0-2])$'),
  CONSTRAINT ck_payment_month_flags CHECK (has_snapshot IN (0,1) AND has_bridge IN (0,1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款整月同步和跨月账期状态';

CREATE TABLE IF NOT EXISTS `autowork`.`payment_bills` (
  bill_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  bill_source ENUM('snapshot','related') NOT NULL COMMENT '整月主表或跨月订单明细',
  bill_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL COMMENT '接口月度账单 ID',
  sort_order INT UNSIGNED NOT NULL DEFAULT 0 COMMENT '同一来源的账单顺序',
  contract_no VARCHAR(128) COLLATE utf8mb4_bin NOT NULL DEFAULT '',
  club_name VARCHAR(255) NOT NULL DEFAULT '',
  table_no VARCHAR(128) NOT NULL DEFAULT '',
  equipment_count INT NOT NULL COMMENT '账单设备数',
  pay_count INT NULL COMMENT '收费设备数，NULL 为未提供，负数为待核异常',
  payment_state VARCHAR(64) NOT NULL DEFAULT '' COMMENT '接口原值，0 未付，1 已付',
  is_trial TINYINT UNSIGNED NULL COMMENT 'NULL 为试用标记未知',
  payable DECIMAL(20,4) NULL COMMENT '减免后应付参考',
  order_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL DEFAULT '',
  is_refund TINYINT UNSIGNED NOT NULL DEFAULT 0,
  issue TEXT NULL COMMENT '接口字段冲突原因',
  channel VARCHAR(128) NOT NULL DEFAULT '',
  order_no VARCHAR(128) COLLATE utf8mb4_bin NOT NULL DEFAULT '',
  order_original DECIMAL(20,4) NULL COMMENT '整笔订单原价',
  order_price DECIMAL(20,4) NULL COMMENT '整笔订单实付',
  rent DECIMAL(20,4) NULL COMMENT '单台租金',
  total_rent DECIMAL(20,4) NULL COMMENT '本期总额',
  bill_price DECIMAL(20,4) NULL COMMENT '本期实际应收',
  discount_amount DECIMAL(20,4) NULL COMMENT '本期优惠',
  bill_payable DECIMAL(20,4) NULL COMMENT '本期 payableAmount，不能单独证明已付款',
  raw_amounts JSON NULL COMMENT '保留原始金额文本及异常值',
  PRIMARY KEY (bill_month, bill_source, bill_id),
  KEY ix_payment_bill_id (bill_id),
  KEY ix_payment_bill_contract (contract_no, bill_month),
  KEY ix_payment_bill_state (bill_month, payment_state, is_trial),
  KEY ix_payment_bill_club (club_name, bill_month),
  KEY ix_payment_bill_order (order_id),
  KEY ix_payment_bill_order_no (order_no),
  CONSTRAINT ck_payment_bill_flags CHECK ((is_trial IS NULL OR is_trial IN (0,1)) AND is_refund IN (0,1)),
  CONSTRAINT fk_payment_bill_period FOREIGN KEY (bill_month) REFERENCES `autowork`.`payment_months` (bill_month)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款月度账单与补缴预付明细';

CREATE TABLE IF NOT EXISTS `autowork`.`payment_contract_tables` (
  bill_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  contract_no VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
  table_no VARCHAR(128) COLLATE utf8mb4_bin NOT NULL COMMENT '当月接口绑定桌号',
  PRIMARY KEY (bill_month, contract_no, table_no),
  KEY ix_payment_contract_table (table_no, bill_month),
  KEY ix_payment_contract_month (contract_no, bill_month),
  CONSTRAINT fk_payment_table_period FOREIGN KEY (bill_month) REFERENCES `autowork`.`payment_months` (bill_month)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款按月保留的合同绑定桌号，允许冲突共存';

CREATE TABLE IF NOT EXISTS `autowork`.`payment_manual_links` (
  bill_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
  bill_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NULL COMMENT '历史失效归属可能暂时没有账期',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (bill_id),
  UNIQUE KEY uq_payment_manual_period (bill_month, bill_id),
  CONSTRAINT ck_payment_link_month CHECK (bill_month IS NULL OR bill_month REGEXP '^[1-9][0-9]{3}-(0[1-9]|1[0-2])$')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款人工归属，无明细时表示已失效待重选';

CREATE TABLE IF NOT EXISTS `autowork`.`payment_manual_desks` (
  bill_id VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
  bill_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  binding_row BIGINT NOT NULL COMMENT '正值为历史台账行号，负值为球桌管理设备 ID 的相反数',
  device_id BIGINT UNSIGNED NULL COMMENT '已核实的球桌管理设备 ID',
  PRIMARY KEY (bill_id, binding_row),
  UNIQUE KEY uq_payment_manual_row (bill_month, binding_row),
  UNIQUE KEY uq_payment_manual_device (bill_month, device_id),
  KEY ix_payment_manual_owner (bill_month, bill_id),
  CONSTRAINT ck_payment_manual_row CHECK (binding_row <> 0),
  CONSTRAINT fk_payment_manual_owner FOREIGN KEY (bill_month, bill_id) REFERENCES `autowork`.`payment_manual_links` (bill_month, bill_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款人工归属桌台，同月同桌只允许一笔人工归属';

CREATE TABLE IF NOT EXISTS `autowork`.`payment_billing_starts` (
  device_id BIGINT UNSIGNED NOT NULL COMMENT '球桌管理设备 ID',
  contract_no VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
  club_name VARCHAR(255) NOT NULL,
  venue_code VARCHAR(128) NOT NULL,
  table_no VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
  start_month CHAR(7) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'YYYY-MM，此前不计费',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (device_id),
  UNIQUE KEY uq_payment_start_contract_table (contract_no, table_no),
  KEY ix_payment_start_site (venue_code, table_no),
  CONSTRAINT ck_payment_start_month CHECK (start_month REGEXP '^[1-9][0-9]{3}-(0[1-9]|1[0-2])$'),
  CONSTRAINT ck_payment_start_device CHECK (device_id > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci COMMENT='设备收款已核实的合同起收月及适用设备';
