from django.urls import path

from . import views

app_name = "learning"

urlpatterns = [
    path("me/learning/", views.my_learning, name="my_learning"),
    path("me/learning/<uuid:pk>/", views.module_page, name="module"),
    path("me/learning/<uuid:pk>/view/<slug:key>/", views.view_step, name="view_step"),
    path("me/learning/<uuid:pk>/quiz/<slug:key>/", views.quiz, name="quiz"),
    path("me/learning/<uuid:pk>/practice/<slug:key>/", views.practice, name="practice"),
    path("me/calendar/", views.calendar, name="calendar"),
    path("team/practice/", views.review_queue, name="review_queue"),
    path("team/practice/<uuid:pk>/", views.review, name="review"),
    path("hr/learning/", views.hr_modules, name="hr_modules"),
    path("hr/learning/modules/<uuid:pk>/", views.hr_module, name="hr_module"),
    path("hr/learning/people/", views.hr_people, name="hr_people"),
    path("hr/learning/people/<uuid:pk>/", views.hr_person, name="hr_person"),
]
