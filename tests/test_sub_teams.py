"""Sub-teams: creation rules, notifications, who hears about an assignment,
admin read-only, and the analytics comparison."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from rest_framework.test import APIClient

from incidents.models import Incident, ResponderAssignment
from notifications.inapp import notify_incident_reported
from notifications.models import InAppNotification
from teams.models import EmergencyCategory, ResponseTeam, SubTeam, TeamMember
from users.models import User

pytestmark = pytest.mark.django_db


# If your User manager needs different arguments, change only this function.
def make_user(email, role):
    return User.objects.create_user(
        email=email, password='Str0ng-pass-123', full_name=email.split('@')[0], role=role
    )


def as_user(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def make_team(name, prefix, people=12):
    team = ResponseTeam.objects.create(
        team_name=name, hotline_number='999', team_email=f'{prefix}@example.com'
    )
    leader = make_user(f'{prefix}-lead@example.com', 'team_leader')
    team.leader = leader
    team.save()
    TeamMember.objects.create(team=team, user=leader)
    members = [
        TeamMember.objects.create(team=team, user=make_user(f'{prefix}-m{i}@example.com', 'team_member'))
        for i in range(people)
    ]
    category = EmergencyCategory.objects.create(category_name=f'{name} emergency', team=team)
    return SimpleNamespace(team=team, leader=leader, members=members, category=category)


@pytest.fixture
def w():
    fire = make_team('Fire', 'fire')
    other = make_team('Medical', 'med', people=5)
    fire.other = other
    fire.admin = make_user('admin@example.com', 'general_admin')
    fire.reporter = make_user('reporter@example.com', 'general_user')
    return fire


def ids(members):
    return [str(m.id) for m in members]


def create_sub(w, name, members):
    return as_user(w.leader).post(
        '/api/teams/sub-teams/', {'name': name, 'member_ids': ids(members)}, format='json'
    )


def make_incident(w, **extra):
    return Incident.objects.create(
        reporter=w.reporter, category=w.category, team=w.team, report_method='form',
        description='Smoke in the market', ai_severity='high', **extra
    )


# ---- creating --------------------------------------------------------------

def test_leader_creates_sub_team_and_members_are_told(w):
    response = create_sub(w, 'Team A', w.members[:5])
    assert response.status_code == 201, response.data
    assert response.data['member_count'] == 5
    told = InAppNotification.objects.filter(kind='sub_team')
    assert set(told.values_list('user_id', flat=True)) == {m.user_id for m in w.members[:5]}
    assert all('Team A' in n.message for n in told)
    assert all(n.incident_id is None for n in told)


def test_a_sub_team_needs_five_people(w):
    response = create_sub(w, 'Team A', w.members[:4])
    assert response.status_code == 400
    assert 'at least 5' in response.data['detail']
    assert not SubTeam.objects.exists()


def test_a_person_can_be_in_only_one_sub_team(w):
    assert create_sub(w, 'Team A', w.members[:5]).status_code == 201
    response = create_sub(w, 'Team B', w.members[4:9])
    assert response.status_code == 400
    assert 'only one sub-team' in response.data['detail']


def test_cannot_pick_people_from_another_team(w):
    response = create_sub(w, 'Team A', w.members[:4] + [w.other.members[0]])
    assert response.status_code == 400


def test_names_must_be_unique_in_a_team_ignoring_case(w):
    assert create_sub(w, 'Team A', w.members[:5]).status_code == 201
    assert create_sub(w, 'team a', w.members[5:10]).status_code == 400


def test_the_leader_cannot_be_put_in_a_sub_team(w):
    team_leader_member = TeamMember.objects.get(user=w.leader)
    response = create_sub(w, 'Team A', w.members[:4] + [team_leader_member])
    assert response.status_code == 400


# ---- editing ---------------------------------------------------------------

def test_cannot_shrink_below_five(w):
    sub = create_sub(w, 'Team A', w.members[:5]).data
    response = as_user(w.leader).patch(
        f'/api/teams/sub-teams/{sub["id"]}/', {'member_ids': ids(w.members[:4])}, format='json'
    )
    assert response.status_code == 400


def test_adding_a_member_tells_them(w):
    sub = create_sub(w, 'Team A', w.members[:5]).data
    response = as_user(w.leader).patch(
        f'/api/teams/sub-teams/{sub["id"]}/', {'member_ids': ids(w.members[:6])}, format='json'
    )
    assert response.status_code == 200
    assert response.data['member_count'] == 6
    assert InAppNotification.objects.filter(
        user=w.members[5].user, kind='sub_team', message__contains='Team A'
    ).exists()


def test_another_teams_leader_cannot_touch_it(w):
    sub = create_sub(w, 'Team A', w.members[:5]).data
    stranger = as_user(w.other.leader)
    assert stranger.patch(f'/api/teams/sub-teams/{sub["id"]}/', {'name': 'X'}, format='json').status_code == 404
    assert stranger.delete(f'/api/teams/sub-teams/{sub["id"]}/').status_code == 404
    assert stranger.get('/api/teams/sub-teams/').data == []


def test_cannot_delete_a_sub_team_that_handled_incidents(w):
    sub = create_sub(w, 'Team A', w.members[:5]).data
    make_incident(w, sub_team=SubTeam.objects.get(pk=sub['id']))
    response = as_user(w.leader).delete(f'/api/teams/sub-teams/{sub["id"]}/')
    assert response.status_code == 400
    assert SubTeam.objects.filter(pk=sub['id']).exists()


def test_an_empty_history_sub_team_can_be_deleted(w):
    sub = create_sub(w, 'Team A', w.members[:5]).data
    assert as_user(w.leader).delete(f'/api/teams/sub-teams/{sub["id"]}/').status_code == 204


# ---- admin: look but do not touch ------------------------------------------------

def test_admin_can_see_every_sub_team_but_not_change_any(w):
    a = create_sub(w, 'Team A', w.members[:5]).data
    create_sub(w.other, 'Team Z', w.other.members[:5])
    admin = as_user(w.admin)
    assert len(admin.get('/api/teams/sub-teams/').data) == 2
    assert admin.get(f'/api/teams/sub-teams/{a["id"]}/').status_code == 200
    assert admin.post('/api/teams/sub-teams/', {'name': 'N', 'member_ids': ids(w.members[5:10])}, format='json').status_code == 403
    assert admin.patch(f'/api/teams/sub-teams/{a["id"]}/', {'name': 'N'}, format='json').status_code == 403
    assert admin.delete(f'/api/teams/sub-teams/{a["id"]}/').status_code == 403
    assert SubTeam.objects.get(pk=a['id']).name == 'Team A'


def test_a_member_sees_only_their_own_sub_team(w):
    create_sub(w, 'Team A', w.members[:5])
    create_sub(w, 'Team B', w.members[5:10])
    rows = as_user(w.members[0].user).get('/api/teams/sub-teams/').data
    assert [r['name'] for r in rows] == ['Team A']


# ---- assignment: only that sub-team hears --------------------------------------------

def assign(w, incident, sub_id):
    return as_user(w.leader).post(
        f'/api/incidents/{incident.id}/assign/', {'sub_team_id': sub_id}, format='json'
    )


def test_assigning_to_a_sub_team_reaches_only_that_sub_team(w):
    a = create_sub(w, 'Team A', w.members[:5]).data
    create_sub(w, 'Team B', w.members[5:10])
    incident = make_incident(w)
    InAppNotification.objects.all().delete()

    response = assign(w, incident, a['id'])
    assert response.status_code == 200, response.data

    incident.refresh_from_db()
    assert incident.status == 'assigned'
    assert str(incident.sub_team_id) == a['id']
    assigned_users = set(
        ResponderAssignment.objects.filter(incident=incident).values_list('team_member__user_id', flat=True)
    )
    assert assigned_users == {m.user_id for m in w.members[:5]}
    told = set(InAppNotification.objects.filter(kind='assigned').values_list('user_id', flat=True))
    assert told == assigned_users


def test_other_sub_teams_cannot_see_the_incident(w):
    a = create_sub(w, 'Team A', w.members[:5]).data
    create_sub(w, 'Team B', w.members[5:10])
    incident = make_incident(w)
    assign(w, incident, a['id'])

    in_a = as_user(w.members[0].user).get('/api/incidents/')
    in_b = as_user(w.members[5].user).get('/api/incidents/')
    unplaced = as_user(w.members[10].user).get('/api/incidents/')
    listed = lambda r: [row['id'] for row in (r.data if isinstance(r.data, list) else r.data['results'])]
    assert str(incident.id) in listed(in_a)
    assert str(incident.id) not in listed(in_b)
    assert str(incident.id) not in listed(unplaced)
    assert as_user(w.members[5].user).get(f'/api/incidents/{incident.id}/').status_code == 404
    assert str(incident.id) in listed(as_user(w.leader).get('/api/incidents/'))


def test_a_team_with_sub_teams_must_pick_one(w):
    create_sub(w, 'Team A', w.members[:5])
    incident = make_incident(w)
    response = as_user(w.leader).post(
        f'/api/incidents/{incident.id}/assign/', {'team_member_ids': ids(w.members[:2])}, format='json'
    )
    assert response.status_code == 400


def test_cannot_assign_to_another_teams_sub_team(w):
    create_sub(w, 'Team A', w.members[:5])
    z = create_sub(w.other, 'Team Z', w.other.members[:5]).data
    incident = make_incident(w)
    assert assign(w, incident, z['id']).status_code == 400


def test_a_team_without_sub_teams_still_assigns_people_directly(w):
    incident = make_incident(w)
    response = as_user(w.leader).post(
        f'/api/incidents/{incident.id}/assign/', {'team_member_ids': ids(w.members[:2])}, format='json'
    )
    assert response.status_code == 200
    assert ResponderAssignment.objects.filter(incident=incident).count() == 2


def test_new_incident_notices_go_to_leaders_only_once_sub_teams_exist(w):
    incident = make_incident(w)
    notify_incident_reported(incident)
    before = set(InAppNotification.objects.filter(kind='incident_reported').values_list('user_id', flat=True))
    assert {m.user_id for m in w.members} <= before          # everyone, as before

    InAppNotification.objects.all().delete()
    create_sub(w, 'Team A', w.members[:5])
    InAppNotification.objects.all().delete()
    notify_incident_reported(incident)
    after = set(InAppNotification.objects.filter(kind='incident_reported').values_list('user_id', flat=True))
    assert after == {w.leader.id, w.admin.id}


# ---- the report: who handled it, who got more ----------------------------------------------

def test_the_incident_says_which_sub_team_handled_it(w):
    a = create_sub(w, 'Team A', w.members[:5]).data
    incident = make_incident(w)
    assign(w, incident, a['id'])
    mine = as_user(w.reporter).get('/api/incidents/')
    rows = mine.data if isinstance(mine.data, list) else mine.data['results']
    assert rows[0]['sub_team_name'] == 'Team A'


def test_analytics_compares_sub_teams(w):
    a = create_sub(w, 'Team A', w.members[:5]).data
    b = create_sub(w, 'Team B', w.members[5:10]).data
    for _ in range(2):
        assign(w, make_incident(w), a['id'])
    done = make_incident(w)
    assign(w, done, b['id'])
    Incident.objects.filter(pk=done.pk).update(
        status='resolved', resolved_at=done.created_at + timedelta(hours=1)
    )

    data = as_user(w.leader).get('/api/analytics/dashboard/').data
    rows = {r['sub_team_name']: r for r in data['by_sub_team']}
    assert rows['Team A']['total_incidents'] == 2
    assert rows['Team A']['active_incidents'] == 2
    assert rows['Team B']['total_incidents'] == 1
    assert rows['Team B']['resolved_incidents'] == 1
    assert rows['Team B']['average_response_time_seconds'] == pytest.approx(3600, abs=5)
    assert data['by_sub_team'][0]['sub_team_name'] == 'Team A'   # most assignments first

    admin_rows = as_user(w.admin).get('/api/analytics/dashboard/').data['by_sub_team']
    assert {r['sub_team_name'] for r in admin_rows} == {'Team A', 'Team B'}
