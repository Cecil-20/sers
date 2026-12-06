from rest_framework.routers import DefaultRouter
from .views import ResponseTeamViewSet, EmergencyCategoryViewSet
from .subteams import SubTeamViewSet

router = DefaultRouter()
router.register('response-teams', ResponseTeamViewSet)
router.register('categories', EmergencyCategoryViewSet)
router.register('sub-teams', SubTeamViewSet, basename='sub-team')

urlpatterns = router.urls
