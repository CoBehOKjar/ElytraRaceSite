from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0001_initial")]

    # Для внешнего ключа автора сохраняем предусмотренное схемой SET NULL.
    operations = [
        migrations.RunSQL(
            """
            CREATE TRIGGER audit_log_no_update
            BEFORE UPDATE ON audit_log
            WHEN NEW.actor_user_id IS NOT NULL OR OLD.actor_user_id IS NULL
              OR NEW.id IS NOT OLD.id OR NEW.action IS NOT OLD.action
              OR NEW.object_type IS NOT OLD.object_type OR NEW.object_id IS NOT OLD.object_id
              OR NEW.before IS NOT OLD.before OR NEW.after IS NOT OLD.after
              OR NEW.created_at IS NOT OLD.created_at
            BEGIN
                SELECT RAISE(ABORT, 'audit_log is append-only');
            END;
            """,
            reverse_sql="DROP TRIGGER audit_log_no_update",
        ),
        migrations.RunSQL(
            """
            CREATE TRIGGER audit_log_no_delete
            BEFORE DELETE ON audit_log
            BEGIN
                SELECT RAISE(ABORT, 'audit_log is append-only');
            END;
            """,
            reverse_sql="DROP TRIGGER audit_log_no_delete",
        ),
    ]
