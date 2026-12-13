from django.db import migrations


def register_show(apps, schema_editor):
    show = apps.get_model("main", "MusicShow")
    shows = show.objects.using(schema_editor.connection.alias)
    # A fresh install restores the original six first to preserve their IDs.
    if shows.exists():
        shows.get_or_create(
            slug="show-k-pop", defaults={"name": "SHOW K-POP", "active": True}
        )


class Migration(migrations.Migration):
    dependencies = [("main", "0018_show_champion_2018_10_03_win")]
    operations = [migrations.RunPython(register_show, migrations.RunPython.noop)]
