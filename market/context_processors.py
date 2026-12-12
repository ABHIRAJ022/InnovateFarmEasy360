def notifications(request):
    unread_count = 0
    if request.user.is_authenticated:
        unread_count = request.user.notifications.filter(read_at__isnull=True).count()
    return {"unread_notifications": unread_count}
