import resend
from django.conf import settings
from .models import Notification
from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync

resend.api_key = settings.RESEND_API_KEY


def _group_send(group, payload):
    try:
        async_to_sync(get_channel_layer().group_send)(group, payload)
    except Exception as e:
        print(f'WebSocket broadcast error ({group}): {e}')


def team_uses_sub_teams(team_id):
    from teams.models import SubTeam
    return bool(team_id) and SubTeam.objects.filter(team_id=team_id).exists()


def _leader_groups(team_id):
    from teams.models import TeamMember
    ids = TeamMember.objects.filter(team_id=team_id, user__role='team_leader').values_list(
        'user_id', flat=True
    )
    return [f'user_{uid}' for uid in ids]


def new_incident_groups(incident):
    """Who hears live about a NEW incident. A team with sub-teams: only its
    leaders (they choose the sub-team). Otherwise the whole team, as before."""
    if not incident.team_id:
        return []
    if team_uses_sub_teams(incident.team_id):
        return _leader_groups(incident.team_id)
    return [f'team_{incident.team_id}']


def dispatch_incident_notifications(incident, ai_result):
    subject = f'New Incident [{ai_result["severity"]}] — {incident.reference_no}'
    html_body = f"""
        <h2>New Incident Reported</h2>
        <p><strong>Category:</strong> {incident.category.category_name}</p>
        <p><strong>Description:</strong> {incident.description}</p>
        <p><strong>AI Severity:</strong> {ai_result['severity']}</p>
        <p><strong>AI Classification:</strong> {ai_result['classification']}</p>
        <p><strong>Recommended Protocol:</strong> {ai_result['protocol']}</p>
        <p><strong>Location:</strong> {incident.latitude}, {incident.longitude}</p>
    """
    delivery_status = 'sent'
    try:
        resend.Emails.send({
            "from": settings.DEFAULT_FROM_EMAIL,
            "to": [incident.team.team_email],
            "subject": subject,
            "html": html_body,
        })
    except Exception as e:
        print(f'Resend API error: {e}')
        delivery_status = 'failed'
    Notification.objects.create(
        incident=incident, channel='email',
        recipient=incident.team.team_email, delivery_status=delivery_status
    )

    alert = {
        'type': 'incident_alert',
        'incident_id': str(incident.id),
        'reference_no': incident.reference_no,
        'severity': ai_result['severity'],
        'category': incident.category.category_name,
        'report_method': incident.report_method,
    }
    for group in new_incident_groups(incident):
        _group_send(group, alert)
    _group_send('admins', alert)
    Notification.objects.create(
        incident=incident, channel='websocket',
        recipient=f'team_{incident.team.id}', delivery_status='sent'
    )


def broadcast_incident_status(incident, old_status, new_status):
    """Push a status change. A team with sub-teams: its leaders and the people
    assigned to this incident. Otherwise the whole team. Always the admins and
    the person who reported it."""
    payload = {
        'type': 'incident_status',
        'incident_id': str(incident.id),
        'reference_no': incident.reference_no,
        'old_status': old_status,
        'status': new_status,
    }
    groups = set()
    if incident.team_id:
        if team_uses_sub_teams(incident.team_id):
            groups.update(_leader_groups(incident.team_id))
            for uid in incident.assignments.values_list('team_member__user_id', flat=True):
                groups.add(f'user_{uid}')
        else:
            groups.add(f'team_{incident.team_id}')
    groups.add('admins')
    if incident.reporter_id:
        groups.add(f'user_{incident.reporter_id}')
    for group in groups:
        _group_send(group, payload)


def broadcast_incident_assigned(incident, team_members):
    """Live alert for the people who were just assigned (team_members need user loaded)."""
    alert = {
        'type': 'incident_alert',
        'incident_id': str(incident.id),
        'reference_no': incident.reference_no,
        'severity': incident.ai_severity or 'medium',
        'category': incident.category.category_name if incident.category else 'Incident',
        'report_method': incident.report_method,
    }
    for member in team_members:
        _group_send(f'user_{member.user_id}', alert)
