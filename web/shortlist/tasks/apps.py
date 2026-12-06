from django.apps import AppConfig


class TasksConfig(AppConfig):
    name = "shortlist.tasks"
    label = "background"  # "tasks" reads like Django's own django.tasks
