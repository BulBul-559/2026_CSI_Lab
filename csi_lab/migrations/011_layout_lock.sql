-- Entering the plan freezes the entire layout, including unused points.
ALTER TABLE job ADD COLUMN layout_locked INTEGER NOT NULL DEFAULT 0
    CHECK (layout_locked IN (0,1));
UPDATE job SET layout_locked=1 WHERE EXISTS(SELECT 1 FROM task WHERE task.job_id=job.job_id)
    OR (json_array_length(scope,'$.tx_site_ids') > 0 AND EXISTS(
        SELECT 1 FROM location l WHERE l.scene_version_id=job.scene_version_id
        AND l.job_id IS (CASE WHEN job.independent_layout THEN job.job_id END)));
-- Older jobs in the same scene may reference one shared layout.
UPDATE job SET layout_locked=1 WHERE independent_layout=0 AND scene_version_id IN
    (SELECT scene_version_id FROM job WHERE independent_layout=0 AND layout_locked=1);
