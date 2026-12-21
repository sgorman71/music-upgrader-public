"""Explicit observation provenance; historical values are never reconstructed."""
def record_backlog_transition(db, changed_at, evidence):
    if type(changed_at) is not int or changed_at <= 0 or not isinstance(evidence,str) or not evidence.strip():
        raise ValueError('Verified deployment time and evidence are required')
    existing=db.execute('SELECT changed_at FROM progress_metric_transitions WHERE id=1').fetchone()[0]
    if existing is not None and existing != changed_at:
        raise ValueError('A different transition is already recorded')
    db.execute("UPDATE progress_metric_transitions SET changed_at=?,precision='approximate',evidence=? WHERE id=1",(changed_at,evidence))
    db.execute('UPDATE progress_snapshots SET definition_version=CASE WHEN observed_at<? THEN 1 ELSE 2 END WHERE definition_version=0',(changed_at,))
