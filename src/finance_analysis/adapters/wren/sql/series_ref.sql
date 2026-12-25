
    SELECT
      f.model_id AS model_id,
      f.row_key AS row_key,
      r.binding_key AS binding_key,
      f.axis_id AS axis_id,
      p.axis_kind AS axis_kind,
      f.period_id AS period_id,
      f.cell_id AS cell_id,
      CAST(f.value AS DOUBLE) AS value,
      f.value_raw AS value_raw,
      f.value_dec AS value_dec,
      f.normalized_value AS normalized_value,
      f.normalized_value_supplied AS normalized_value_supplied,
      f.value_status AS value_status,
      r.sheet AS sheet,
      r.label AS label,
      r.label_path_text AS label_path_text,
      r.kind AS kind,
      r.unit AS unit,
      r.unit_per AS unit_per,
      r.currency AS currency,
      r.scale AS scale,
      r.scale_factor AS scale_factor,
      p.period_index AS period_index,
      p.period_key_base AS period_key_base,
      p.period_marker AS period_marker,
      p.period_start AS period_start,
      p.period_end AS period_end,
      p.calendar_year AS calendar_year,
      b.concept AS concept,
      b.effective_concept AS effective_concept,
      b.status AS mapping_status,
      b.is_primary AS is_primary,
      b.source AS concept_source,
      CAST(b.confidence AS DOUBLE) AS concept_confidence,
      ps.phase AS phase,
      rs.sign AS sign,
      rs.aggregation AS aggregation
    FROM (
      SELECT * FROM read_parquet('{fact}')
      UNION ALL BY NAME
      SELECT CAST(NULL AS BOOLEAN) AS normalized_value_supplied, CAST(NULL AS VARCHAR) AS value_raw WHERE FALSE
    ) f
    JOIN (
      SELECT * FROM read_parquet('{dim_row}')
      UNION ALL BY NAME
      SELECT CAST(NULL AS VARCHAR) AS unit_per WHERE FALSE
    ) r
      ON f.model_id = r.model_id AND f.build_key = r.build_key AND f.row_key = r.row_key
    JOIN read_parquet('{dim_period}') p
      ON f.model_id = p.model_id AND f.build_key = p.build_key
     AND f.axis_id = p.axis_id AND f.period_id = p.period_id
    LEFT JOIN read_parquet('{bindings}') b
      ON f.model_id = b.model_id AND f.build_key = b.build_key AND f.row_key = b.row_key
    LEFT JOIN read_parquet('{row_sem}') rs
      ON f.model_id = rs.model_id AND f.build_key = rs.build_key AND f.row_key = rs.row_key
    LEFT JOIN read_parquet('{period_sem}') ps
      ON f.model_id = ps.model_id AND f.build_key = ps.build_key
     AND f.axis_id = ps.axis_id AND f.period_id = ps.period_id
    
