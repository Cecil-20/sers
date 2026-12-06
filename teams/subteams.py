"""Sub-teams (Team A, Team B, ...) inside a response team.

Rules:
  * only a team leader of that team can create, rename, change or delete one;
  * a general admin can look at every sub-team but never change one;
  * a sub-team needs at least MIN_MEMBERS people, and a person can be in only
    one sub-team at a time;
  * every person added or removed gets an in-app notification.
"""
import uuid

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from notifications.inapp import create_notification
from .models import SubTeam, SubTeamMember, TeamMember

MIN_MEMBERS = 5
MAX_NAME_LENGTH = 60
ACTIVE_STATUSES = ('assigned', 'in_progress')


class SubTeamPermission(permissions.BasePermission):
    """Everyone on a team may look; only team leaders may change."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if request.method in permissions.SAFE_METHODS:
            return user.role in ('general_admin', 'team_leader', 'team_member')
        return user.role == 'team_leader'


def own_team_id(user):
    membership = user.team_memberships.first()
    return membership.team_id if membership else None


class SubTeamSerializer(serializers.ModelSerializer):
    team_name = serializers.CharField(source='team.team_name', read_only=True)
    member_count = serializers.SerializerMethodField()
    members = serializers.SerializerMethodField()
    total_incidents = serializers.SerializerMethodField()
    active_incidents = serializers.SerializerMethodField()

    class Meta:
        model = SubTeam
        fields = [
            'id', 'name', 'team', 'team_name', 'created_at', 'member_count',
            'members', 'total_incidents', 'active_incidents',
        ]
        read_only_fields = fields

    def get_members(self, obj):
        return [
            {
                'team_member_id': str(link.team_member_id),
                'user_id': str(link.team_member.user_id),
                'full_name': link.team_member.user.full_name or link.team_member.user.email,
            }
            for link in obj.memberships.all()
        ]

    def get_member_count(self, obj):
        return len(obj.memberships.all())

    def get_total_incidents(self, obj):
        value = getattr(obj, 'total_incidents_n', None)
        return value if value is not None else obj.incidents.count()

    def get_active_incidents(self, obj):
        value = getattr(obj, 'active_incidents_n', None)
        if value is not None:
            return value
        return obj.incidents.filter(status__in=ACTIVE_STATUSES).count()


class SubTeamViewSet(viewsets.GenericViewSet):
    serializer_class = SubTeamSerializer
    permission_classes = [SubTeamPermission]
    lookup_value_regex = '[0-9a-fA-F-]{36}'
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']

    # ---- what each person may see -------------------------------------

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return SubTeam.objects.none()
        user = self.request.user
        qs = (
            SubTeam.objects.select_related('team')
            .prefetch_related('memberships__team_member__user')
            .annotate(
                total_incidents_n=Count('incidents', distinct=True),
                active_incidents_n=Count(
                    'incidents', filter=Q(incidents__status__in=ACTIVE_STATUSES), distinct=True
                ),
            )
        )
        if user.role == 'general_admin':
            team = self.request.query_params.get('team')
            if team:
                try:
                    qs = qs.filter(team_id=uuid.UUID(str(team)))
                except ValueError:
                    return qs.none()
            return qs
        if user.role == 'team_leader':
            return qs.filter(team_id=own_team_id(user))
        mine = SubTeamMember.objects.filter(team_member__user=user).values('sub_team_id')
        return qs.filter(pk__in=mine)

    def _data(self, pk):
        return SubTeamSerializer(self.get_queryset().get(pk=pk)).data

    @staticmethod
    def _bad(message):
        return Response({'detail': message}, status=400)

    # ---- validation -----------------------------------------------------

    def _check(self, request, team_id, instance=None):
        """Return (clean, error). clean has 'name' and/or 'members' (TeamMember rows)."""
        data = request.data
        clean = {}

        if instance is None or 'name' in data:
            name = str(data.get('name') or '').strip()
            if not name:
                return None, 'Please give the sub-team a name, for example Team A.'
            if len(name) > MAX_NAME_LENGTH:
                return None, f'The name must be {MAX_NAME_LENGTH} letters or fewer.'
            taken = SubTeam.objects.filter(team_id=team_id, name__iexact=name)
            if instance is not None:
                taken = taken.exclude(pk=instance.pk)
            if taken.exists():
                return None, f'Your team already has a sub-team called {name}.'
            clean['name'] = name

        if instance is None or 'member_ids' in data:
            raw = data.get('member_ids')
            if not isinstance(raw, list):
                return None, 'Please choose the people for this sub-team.'
            try:
                ids = {uuid.UUID(str(item)) for item in raw}
            except ValueError:
                return None, 'One of the people you chose is not valid.'
            if len(ids) < MIN_MEMBERS:
                return None, f'A sub-team needs at least {MIN_MEMBERS} people. You chose {len(ids)}.'
            members = list(
                TeamMember.objects.filter(id__in=ids, team_id=team_id, user__role='team_member')
                .select_related('user')
            )
            if len(members) != len(ids):
                return None, 'You can only choose team members from your own team.'
            busy = SubTeamMember.objects.filter(team_member__in=members).select_related(
                'sub_team', 'team_member__user'
            )
            if instance is not None:
                busy = busy.exclude(sub_team=instance)
            clash = busy.first()
            if clash:
                who = clash.team_member.user.full_name or clash.team_member.user.email
                return None, (
                    f'{who} is already in {clash.sub_team.name}. '
                    'A person can be in only one sub-team.'
                )
            clean['members'] = members
        return clean, None

    # ---- read -------------------------------------------------------------

    def list(self, request):
        return Response(SubTeamSerializer(self.get_queryset(), many=True).data)

    def retrieve(self, request, pk=None):
        return Response(SubTeamSerializer(self.get_object()).data)

    @action(detail=False, methods=['get'], url_path='candidates')
    def candidates(self, request):
        """People a leader can put in a sub-team, and where they are now."""
        if request.user.role != 'team_leader':
            return Response([])
        team_id = own_team_id(request.user)
        people = (
            TeamMember.objects.filter(team_id=team_id, user__role='team_member')
            .select_related('user', 'sub_team_membership__sub_team')
            .order_by('user__full_name')
        )
        rows = []
        for person in people:
            link = getattr(person, 'sub_team_membership', None)
            rows.append({
                'team_member_id': str(person.id),
                'user_id': str(person.user_id),
                'full_name': person.user.full_name or person.user.email,
                'sub_team_id': str(link.sub_team_id) if link else None,
                'sub_team_name': link.sub_team.name if link else None,
            })
        return Response(rows)

    # ---- change (team leaders only, enforced by SubTeamPermission) ----------

    def create(self, request):
        team_id = own_team_id(request.user)
        if not team_id:
            return self._bad('You are not part of a team yet.')
        clean, error = self._check(request, team_id)
        if error:
            return self._bad(error)
        try:
            with transaction.atomic():
                sub = SubTeam.objects.create(
                    team_id=team_id, name=clean['name'], created_by=request.user
                )
                SubTeamMember.objects.bulk_create(
                    [SubTeamMember(sub_team=sub, team_member=m) for m in clean['members']]
                )
                for member in clean['members']:
                    create_notification(
                        member.user, None, 'sub_team', f'You were added to {sub.name}.'
                    )
        except IntegrityError:
            return self._bad(f'Your team already has a sub-team called {clean["name"]}.')
        return Response(self._data(sub.pk), status=201)

    def partial_update(self, request, pk=None):
        sub = self.get_object()
        clean, error = self._check(request, sub.team_id, instance=sub)
        if error:
            return self._bad(error)
        try:
            with transaction.atomic():
                if 'name' in clean and clean['name'] != sub.name:
                    sub.name = clean['name']
                    sub.save(update_fields=['name'])
                if 'members' in clean:
                    wanted = {m.id: m for m in clean['members']}
                    current = {
                        link.team_member_id: link
                        for link in sub.memberships.select_related('team_member__user')
                    }
                    for member_id, link in current.items():
                        if member_id not in wanted:
                            create_notification(
                                link.team_member.user, None, 'sub_team',
                                f'You were removed from {sub.name}.',
                            )
                            link.delete()
                    for member_id, member in wanted.items():
                        if member_id not in current:
                            SubTeamMember.objects.create(sub_team=sub, team_member=member)
                            create_notification(
                                member.user, None, 'sub_team', f'You were added to {sub.name}.'
                            )
        except IntegrityError:
            return self._bad('That name or person is already used. Please check and try again.')
        return Response(self._data(sub.pk))

    def destroy(self, request, pk=None):
        sub = self.get_object()
        if sub.incidents.exists():
            return self._bad(
                'This sub-team has handled incidents, so it cannot be deleted. '
                'You can still rename it or change its people.'
            )
        with transaction.atomic():
            for link in sub.memberships.select_related('team_member__user'):
                create_notification(
                    link.team_member.user, None, 'sub_team', f'{sub.name} was removed.'
                )
            sub.delete()
        return Response(status=204)
