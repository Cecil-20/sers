"""Incident lists come back newest report first."""
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from incidents.models import Incident
from teams.models import EmergencyCategory, ResponseTeam, TeamMember
from users.models import User

pytestmark = pytest.mark.django_db


# If your User manager needs different arguments, change only this function.
def make_user(email, role):
    return User.objects.create_user(
        email=email, password='Str0ng-pass-123', full_name=email.split('@')[0], role=role
    )


def listed(response):
    data = response.data if isinstance(response.data, list) else response.data['results']
    return [row['reference_no'] for row in data]


def test_incidents_are_listed_newest_first():
    team = ResponseTeam.objects.create(team_name='Fire', hotline_number='999', team_email='f@example.com')
    leader = make_user('order-lead@example.com', 'team_leader')
    TeamMember.objects.create(team=team, user=leader)
    reporter = make_user('order-rep@example.com', 'general_user')
    category = EmergencyCategory.objects.create(category_name='Order fire', team=team)

    now = timezone.now()
    refs = {}
    for name, age in [('old', 5), ('newest', 0), ('middle', 2)]:
        incident = Incident.objects.create(
            reporter=reporter, category=category, team=team, report_method='form', description=name
        )
        Incident.objects.filter(pk=incident.pk).update(created_at=now - timedelta(days=age))
        refs[name] = incident.reference_no

    expected = [refs['newest'], refs['middle'], refs['old']]
    for user in (leader, reporter):
        client = APIClient()
        client.force_authenticate(user)
        assert listed(client.get('/api/incidents/')) == expected
