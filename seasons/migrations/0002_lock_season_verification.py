from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("seasons", "0001_initial")]
    operations = [
        migrations.RunSQL(
            sql="""
                CREATE TRIGGER season_verification_immutable
                BEFORE UPDATE OF require_verification ON seasons_season
                WHEN NEW.require_verification IS NOT OLD.require_verification
                BEGIN
                    SELECT RAISE(ABORT, 'season_verification_immutable');
                END;
            """,
            reverse_sql="DROP TRIGGER season_verification_immutable;",
        ),
    ]
