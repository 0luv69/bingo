from django.db import migrations


def inactive_means_left(apps, schema_editor):
    """connection_status becomes the only member status."""
    RoomMember = apps.get_model('game', 'RoomMember')
    RoomMember.objects.filter(
        is_active=False, connection_status__in=['connected', 'disconnected']
    ).update(connection_status='left')


class Migration(migrations.Migration):
    dependencies = [('game', '0011_profile')]

    operations = [
        migrations.RunPython(inactive_means_left, migrations.RunPython.noop),
        migrations.RemoveField(model_name='roommember', name='is_active'),
    ]
