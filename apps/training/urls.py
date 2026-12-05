from django.urls import path

from . import views, voice_views

app_name = "training"

urlpatterns = [
    path("me/training/", views.my_training, name="my_training"),
    path("me/training/<uuid:pk>/", views.scenario_page, name="scenario"),
    path("training/attempts/<uuid:pk>/", views.attempt_page, name="attempt"),
    path("team/training/", views.review_queue, name="review_queue"),
    path("hr/training/", views.hr_training, name="hr_training"),
    path("me/voice/<uuid:pk>/", voice_views.consent, name="voice_consent"),
    path("voice/sessions/<uuid:pk>/", voice_views.session_page, name="voice_session"),
    path("voice/sessions/<uuid:pk>/sdp/", voice_views.sdp, name="voice_sdp"),
    path("voice/sessions/<uuid:pk>/end/", voice_views.end, name="voice_end"),
    path("voice/sessions/<uuid:pk>/result/", voice_views.result, name="voice_result"),
]
