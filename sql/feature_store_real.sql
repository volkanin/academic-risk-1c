-- Feature Store на реальных витринах: срез признаков на произвольную дату.
-- Расчет повторяет режим среза на дату модуля src/features/real_points.py;
-- согласованность двух реализаций проверяет src/features/verify_real.py.
--
-- Единица наблюдения: студент на дату as_of. Берется последнее полугодие
-- студента с учебными отметками не позже даты, наблюдение стоит на саму дату,
-- поэтому долги, общежитие, отпуск и выбытие считаются на as_of. Выбывшие на
-- дату студенты в срез не входят. Целевое событие известно только для
-- прошедших дат (окно от даты до конца следующего полугодия).
--
-- Обозначения полугодий: индекс 2 * год для осеннего (1 июля - 31 января),
-- 2 * год + 1 для весеннего (1 февраля - 30 июня), как в Python-модуле.

CREATE SCHEMA IF NOT EXISTS features;

CREATE INDEX IF NOT EXISTS vs_grades_student_date ON cleaned.vs_grades (student_id, exam_date);
CREATE INDEX IF NOT EXISTS vs_debts_student ON cleaned.vs_debts (student_id);
CREATE INDEX IF NOT EXISTS vs_movements_student_date ON cleaned.vs_movements (student_id, effective_date);

CREATE TABLE IF NOT EXISTS features.fs_students_real (
    as_of            date NOT NULL,
    student_id       text NOT NULL,
    program_id       text,
    faculty          text,
    admission_year   integer,
    observation_date date NOT NULL,
    half             integer NOT NULL,
    semester_no      integer,
    period_end       date,
    age              integer,
    gender           text,
    region           text,
    is_non_local     boolean,
    hostel           boolean,
    privilege        boolean,
    study_form       text,
    basis            text,
    exam_score       numeric,
    semesters_done   integer,
    gpa_mean         double precision,
    gpa_last         double precision,
    gpa_prev         double precision,
    gpa_delta        double precision,
    gpa_slope        double precision,
    gpa_std          double precision,
    worsening_streak integer,
    first_attempt_share double precision,
    n_retries        integer,
    n_no_shows       integer,
    n_fails          integer,
    n_fails_last     integer,
    fail_rate_last   double precision,
    debts_open       integer,
    debts_open_recent integer,
    stale_debts      integer,
    debts_closed     integer,
    debts_days_open  double precision,
    group_gpa_prev   double precision,
    credits_planned  double precision,
    n_exams_planned  double precision,
    on_leave         boolean,
    leaves_taken     integer,
    target           integer,
    PRIMARY KEY (as_of, student_id)
);

-- Реестр построенных срезов
CREATE TABLE IF NOT EXISTS features.fs_snapshots_real (
    as_of          date PRIMARY KEY,
    built_at       timestamptz NOT NULL DEFAULT now(),
    n_students     integer NOT NULL,
    schema_version text NOT NULL
);

-- Историческое заполнение по списку дат: по одной строке на студента и дату.
-- Функция возвращает строки таблицы срезов: имена колонок выходного типа
-- не смешиваются с именами колонок запроса.
DROP FUNCTION IF EXISTS features.backfill_real(date[]);
CREATE OR REPLACE FUNCTION features.backfill_real(dates date[])
RETURNS SETOF features.fs_students_real
LANGUAGE sql STABLE AS $$
WITH d AS (SELECT unnest(dates)::date AS as_of),
stu AS (
    SELECT student_id, program_id, faculty, gender, region, is_non_local, privilege,
           study_form, basis, age, admission_date, admission_year, exam_score
    FROM cleaned.vs_students WHERE is_student
),
g AS (
    -- учебные отметки студентов вуза не позже даты
    SELECT gr.student_id, gr.discipline_id, coalesce(gr.semester, 0) AS semester, gr.attempt_no,
           gr.grade, gr.program_id, gr.exam_date AS last_date, d.as_of,
           2 * extract(year FROM gr.exam_date)::int - (extract(month FROM gr.exam_date) < 7)::int AS half,
           CASE gr.grade WHEN 'Отлично' THEN 5.0 WHEN 'Хорошо' THEN 4.0
                         WHEN 'Удовлетворительно' THEN 3.0 WHEN 'Неудовлетворительно' THEN 2.0 END AS num,
           (gr.grade = 'Неявка') AS no_show,
           (gr.attempt_no >= 2) AS retry,
           (gr.grade IN ('Неудовлетворительно', 'Не зачтено', 'Неявка')) AS fail
    FROM d
    JOIN cleaned.vs_grades gr ON gr.exam_date <= d.as_of
    JOIN stu ON stu.student_id = gr.student_id
    WHERE gr.grade IN ('Отлично', 'Хорошо', 'Удовлетворительно', 'Неудовлетворительно',
                       'Зачтено', 'Не зачтено', 'Неявка')
),
openers AS (
    -- задолженности, открытые учебными ведомостями (не вступительными испытаниями)
    SELECT DISTINCT split_part(event_id, ':', 2) || ':' || split_part(event_id, ':', 3) AS k
    FROM cleaned.vs_grades
    WHERE grade IN ('Отлично', 'Хорошо', 'Удовлетворительно', 'Неудовлетворительно',
                    'Зачтено', 'Не зачтено', 'Неявка')
),
agg AS (
    -- полугодия студента; план берется из последней ведомости полугодия
    SELECT as_of, student_id, half, avg(num) AS gpa,
           (array_agg(program_id ORDER BY last_date, attempt_no, program_id)
              FILTER (WHERE program_id IS NOT NULL)) AS programs,
           (count(*) FILTER (WHERE retry))::int AS retries,
           (count(*) FILTER (WHERE no_show))::int AS no_shows,
           (count(*) FILTER (WHERE fail))::int AS fails,
           count(*)::int AS marks
    FROM g GROUP BY as_of, student_id, half
),
w1 AS (
    SELECT a.*, row_number() OVER w - 1 AS semesters_done,
           lag(half) OVER w AS prev_half, lag(gpa) OVER w AS gpa_lag,
           (count(gpa) OVER w)::int AS n_gpa,
           min(half) OVER (PARTITION BY as_of, student_id) AS first_half,
           max(half) OVER (PARTITION BY as_of, student_id) AS last_half
    FROM agg a
    WINDOW w AS (PARTITION BY as_of, student_id ORDER BY half ROWS UNBOUNDED PRECEDING)
),
w2 AS (SELECT w1.*, CASE WHEN gpa IS NOT NULL THEN n_gpa - 1 END AS x FROM w1),
w3 AS (
    SELECT w2.*, sum(gpa) OVER w AS sum_gpa, sum(x) OVER w AS sx, sum(x * gpa) OVER w AS sxy,
           sum(x * x) OVER w AS sxx, sum(gpa * gpa) OVER w AS syy,
           (sum(retries) OVER w)::int AS n_retries, (sum(no_shows) OVER w)::int AS n_no_shows,
           (sum(fails) OVER w)::int AS n_fails
    FROM w2 WINDOW w AS (PARTITION BY as_of, student_id ORDER BY half ROWS UNBOUNDED PRECEDING)
),
w4 AS (
    SELECT w3.*,
           (programs[array_length(programs, 1)]) AS program_at,
           CASE WHEN gpa IS NOT NULL THEN sum_gpa / n_gpa END AS gpa_mean,
           CASE WHEN prev_half = half - 1 THEN gpa_lag END AS gpa_prev,
           CASE WHEN n_gpa >= 2 THEN (n_gpa * sxy - sx * sum_gpa) / (n_gpa * sxx - sx * sx) END AS gpa_slope,
           CASE WHEN n_gpa >= 2 AND (n_gpa * syy - sum_gpa * sum_gpa) / (n_gpa * (n_gpa - 1.0)) > 1e-12
                THEN sqrt((n_gpa * syy - sum_gpa * sum_gpa) / (n_gpa * (n_gpa - 1.0))) END AS gpa_std,
           fails::float8 / marks AS fail_rate_last
    FROM w3
),
nn AS (
    -- серия падений среднего балла по полугодиям с оценками
    SELECT as_of, student_id, half,
           row_number() OVER (PARTITION BY as_of, student_id ORDER BY half) AS idx,
           (gpa < lag(gpa) OVER (PARTITION BY as_of, student_id ORDER BY half)) AS decline
    FROM agg WHERE gpa IS NOT NULL
),
streaks AS (
    SELECT as_of, student_id, half,
           (idx - max(idx) FILTER (WHERE decline IS NOT TRUE)
                       OVER (PARTITION BY as_of, student_id ORDER BY half ROWS UNBOUNDED PRECEDING))::int AS streak
    FROM nn
),
gk AS (
    SELECT as_of, student_id, half, retry,
           student_id || '|' || coalesce(program_id, '') || '|' || coalesce(discipline_id, '') || '|'
           || semester::text AS k
    FROM g
),
kf AS (
    SELECT as_of, student_id, k, min(half) AS first_half,
           min(half) FILTER (WHERE retry) AS first_retake
    FROM gk GROUP BY as_of, student_id, k
),
newk AS (SELECT as_of, student_id, first_half AS half, count(*) AS new_keys FROM kf GROUP BY 1, 2, 3),
newr AS (
    SELECT as_of, student_id, first_retake AS half, count(*) AS new_retaken
    FROM kf WHERE first_retake IS NOT NULL GROUP BY 1, 2, 3
),
w5 AS (
    SELECT w4.*, coalesce(nk.new_keys, 0) AS new_keys, coalesce(nr.new_retaken, 0) AS new_retaken
    FROM w4
    LEFT JOIN newk nk USING (as_of, student_id, half)
    LEFT JOIN newr nr USING (as_of, student_id, half)
),
w6 AS (
    SELECT w5.*, (sum(new_keys) OVER w)::int AS keys_touched,
           (sum(new_retaken) OVER w)::int AS keys_retaken,
           coalesce(st.streak, 0) AS worsening_streak
    FROM w5
    LEFT JOIN streaks st USING (as_of, student_id, half)
    WINDOW w AS (PARTITION BY as_of, student_id ORDER BY half ROWS UNBOUNDED PRECEDING)
),
feats AS (
    -- последнее полугодие студента на дату
    SELECT w6.*, CASE WHEN keys_touched > 0 THEN 1 - keys_retaken::float8 / keys_touched END AS first_attempt_share
    FROM w6 WHERE half = last_half
),
events AS (
    -- приказы студента не позже даты среза
    SELECT f.as_of, f.student_id, f.half, m.effective_date, m.order_type, m.order_class
    FROM feats f
    JOIN cleaned.vs_movements m ON m.student_id = f.student_id AND m.effective_date <= f.as_of
),
status AS (
    -- последнее событие выбытия или восстановления не позже даты
    SELECT DISTINCT ON (as_of, student_id) as_of, student_id,
           (order_type IN ('Отчисление', 'Выпуск', 'Перевод в другой вуз', 'Уход в академический отпуск')) AS is_exit
    FROM events
    WHERE order_type IN ('Отчисление', 'Выпуск', 'Перевод в другой вуз', 'Уход в академический отпуск',
                         'Восстановление', 'Восстановление из академического отпуска', 'Зачисление в вуз',
                         'Зачисление в вуз вне приемной кампании', 'Перевод из другого вуза')
    ORDER BY as_of, student_id, effective_date DESC, order_type DESC
),
kept AS (
    SELECT f.* FROM feats f LEFT JOIN status s USING (as_of, student_id)
    WHERE coalesce(s.is_exit, false) = false
),
coh AS (
    -- средний балл когорты плана за полугодие
    SELECT as_of, cohort, half, avg(gpa) AS cohort_mean
    FROM (
        SELECT k.as_of, k.half, k.gpa,
               coalesce(st.program_id, '') || '|' || coalesce(st.admission_year, 0)::text AS cohort
        FROM kept k JOIN stu st ON st.student_id = k.student_id
    ) z
    WHERE gpa IS NOT NULL GROUP BY as_of, cohort, half
),
base AS (
    SELECT k.*, s.program_id, s.faculty, s.admission_year, s.gender, s.region, s.is_non_local,
           s.privilege, s.study_form, s.basis, s.exam_score, s.age AS age_reference,
           coalesce(s.program_id, '') || '|' || coalesce(s.admission_year, 0)::text AS cohort,
           CASE WHEN s.admission_date IS NULL THEN k.first_half
                WHEN 2 * extract(year FROM s.admission_date)::int - (extract(month FROM s.admission_date) < 7)::int > k.first_half
                THEN k.first_half
                ELSE 2 * extract(year FROM s.admission_date)::int - (extract(month FROM s.admission_date) < 7)::int END AS base_half
    FROM kept k JOIN stu s ON s.student_id = k.student_id
),
tl AS (
    -- задолженности на дату (условное агрегирование, коррелированных запросов нет)
    SELECT b.as_of, b.student_id,
           (count(*) FILTER (WHERE x.arose_date <= b.as_of))::int
           - (count(*) FILTER (WHERE x.closed_date <= b.as_of))::int AS debts_open,
           (count(*) FILTER (WHERE x.arose_date > b.as_of - 365 AND x.arose_date <= b.as_of
                               AND (x.closed_date IS NULL OR x.closed_date > b.as_of)))::int AS debts_open_recent,
           (count(*) FILTER (WHERE x.closed_date <= b.as_of))::int AS debts_closed,
           (CASE WHEN count(*) FILTER (WHERE x.arose_date <= b.as_of) = 0 THEN NULL
                 ELSE coalesce(sum(x.days_open) FILTER (WHERE x.closed_date <= b.as_of), 0) END)::float8 AS debts_days_open
    FROM base b
    JOIN cleaned.vs_debts x ON x.student_id = b.student_id
    JOIN openers o ON o.k = split_part(x.event_id_open, ':', 2) || ':' || split_part(x.event_id_open, ':', 3)
    GROUP BY b.as_of, b.student_id
),
tlm AS (
    -- академический отпуск
    SELECT e.as_of, e.student_id,
           (count(*) FILTER (WHERE e.order_type = 'Уход в академический отпуск'))::int AS leaves_taken,
           (count(*) FILTER (WHERE e.order_type = 'Уход в академический отпуск')
            > count(*) FILTER (WHERE e.order_type = 'Восстановление из академического отпуска')) AS on_leave
    FROM events e JOIN kept k USING (as_of, student_id)
    GROUP BY e.as_of, e.student_id
),
tgt AS (
    -- целевое событие: отчисление по учебе или оплате после даты до конца следующего полугодия
    SELECT b.as_of, b.student_id, 1 AS target
    FROM base b
    JOIN cleaned.vs_movements m ON m.student_id = b.student_id
    WHERE m.order_type = 'Отчисление' AND m.order_class IN ('академическое', 'финансовое')
      AND m.effective_date > b.as_of
      AND m.effective_date <= CASE WHEN (b.half + 1) % 2 = 0 THEN make_date((b.half + 1) / 2 + 1, 1, 31)
                                   ELSE make_date((b.half + 1) / 2 + 1, 6, 30) END
),
hostel AS (
    -- последний приказ по общежитию не позже даты
    SELECT DISTINCT ON (b.as_of, b.student_id) b.as_of, b.student_id,
           (m.order_type <> 'Выселение из общежития') AS hostel
    FROM base b
    JOIN cleaned.vs_movements m ON m.student_id = b.student_id AND m.effective_date <= b.as_of
    WHERE m.order_type IN ('Заселение в общежитие', 'Переселение в общежитии', 'Выселение из общежития')
    ORDER BY b.as_of, b.student_id, m.effective_date DESC, m.order_type DESC
)
SELECT b.as_of, b.student_id, b.program_id, b.faculty, b.admission_year::int AS admission_year,
       b.as_of AS observation_date, b.half,
       greatest(1, least(12, b.half - b.base_half + 1)) AS semester_no,
       CASE WHEN b.half % 2 = 0 THEN make_date(b.half / 2 + 1, 1, 31)
            ELSE make_date(b.half / 2 + 1, 6, 30) END AS period_end,
       (extract(year FROM b.as_of)::int - (extract(year FROM ref.reference)::int - b.age_reference)
        - (make_date(extract(year FROM b.as_of)::int, extract(month FROM ref.reference)::int,
                     extract(day FROM ref.reference)::int) > b.as_of)::int) AS age,
       b.gender, b.region, b.is_non_local,
       CASE WHEN h.hostel IS NULL AND b.as_of < DATE '2016-09-01' THEN NULL
            ELSE coalesce(h.hostel, false) END AS hostel,
       b.privilege, b.study_form, b.basis, b.exam_score,
       b.semesters_done, b.gpa_mean, b.gpa AS gpa_last, b.gpa_prev, b.gpa - b.gpa_prev AS gpa_delta,
       b.gpa_slope, b.gpa_std, b.worsening_streak, b.first_attempt_share,
       b.n_retries, b.n_no_shows, b.n_fails, b.fails AS n_fails_last, b.fail_rate_last,
       coalesce(tl.debts_open, 0) AS debts_open, coalesce(tl.debts_open_recent, 0) AS debts_open_recent,
       (coalesce(tl.debts_open, 0) - coalesce(tl.debts_open_recent, 0)) AS stale_debts,
       coalesce(tl.debts_closed, 0) AS debts_closed, tl.debts_days_open,
       c.cohort_mean AS group_gpa_prev,
       ld.credits::float8 AS credits_planned, ld.n_exams::float8 AS n_exams_planned,
       coalesce(tlm.on_leave, false) AS on_leave, coalesce(tlm.leaves_taken, 0)::int AS leaves_taken,
       coalesce(tgt.target, 0)::int AS target
FROM base b
CROSS JOIN (SELECT value::date AS reference FROM raw.onec_meta WHERE key = 'students_as_of') ref
LEFT JOIN tl USING (as_of, student_id)
LEFT JOIN tlm USING (as_of, student_id)
LEFT JOIN tgt USING (as_of, student_id)
LEFT JOIN hostel h USING (as_of, student_id)
LEFT JOIN coh c ON c.as_of = b.as_of AND c.cohort = b.cohort AND c.half = b.half - 1
LEFT JOIN cleaned.vs_load ld ON ld.program_id = b.program_at
    AND ld.semester = greatest(1, least(12, b.half - b.base_half + 1))
$$;

-- Построить и сохранить срез на одну дату. Возвращает число студентов.
DROP FUNCTION IF EXISTS features.build_snapshot_real(date);
CREATE OR REPLACE FUNCTION features.build_snapshot_real(as_of_date date) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE n integer;
BEGIN
    DELETE FROM features.fs_students_real WHERE as_of = as_of_date;
    INSERT INTO features.fs_students_real SELECT * FROM features.backfill_real(ARRAY[as_of_date]);
    GET DIAGNOSTICS n = ROW_COUNT;
    INSERT INTO features.fs_snapshots_real (as_of, n_students, schema_version)
    VALUES (as_of_date, n, 'real-1')
    ON CONFLICT (as_of) DO UPDATE SET built_at = now(), n_students = EXCLUDED.n_students;
    RETURN n;
END $$;

-- Последний построенный срез
CREATE OR REPLACE VIEW features.fs_latest_real AS
SELECT s.* FROM features.fs_students_real s
WHERE s.as_of = (SELECT max(as_of) FROM features.fs_students_real);
