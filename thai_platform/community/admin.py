from django.contrib import admin, messages
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from .models import AuditEvent, BoardCategory, Comment, HiddenNewsArticle, ModerationAppeal, NewsComment, NewsLike, Post, Report
from .services import hide_reported_content, is_post_operator, is_report_moderator, moderate_comment, moderate_news_comment, resolve_appeal, resolve_report, restore_news_article, search_posts


@admin.register(BoardCategory)
class BoardCategoryAdmin(admin.ModelAdmin):
    list_display = ['board', 'name', 'slug']
    list_filter = ['board']

    def get_readonly_fields(self, request, obj=None):
        return ['board'] if obj else []


@admin.register(Post)
class PostAdmin(admin.ModelAdmin):
    list_display = ['id', 'display_title', 'author', 'region', 'category', 'status', 'created_at']
    list_filter = ['status', 'region', 'category']
    # search_fields is intentionally empty: search runs through the board rows
    # in get_search_results, which the default model search cannot reach.
    readonly_fields = [field.name for field in Post._meta.fields if field.name not in ('title', 'body')] + ['display_title', 'display_body']
    fields = ['display_title', 'display_body'] + [field.name for field in Post._meta.fields if field.name not in ('title', 'body')]
    actions = None

    @admin.display(description='Title')
    def display_title(self, obj):
        return obj.display_title

    @admin.display(description='Body')
    def display_body(self, obj):
        return obj.display_body

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('noticepost', 'freepost', 'marketpost', 'jobspost', 'livingpost')

    def get_search_results(self, request, queryset, search_term):
        return (search_posts(queryset, search_term), False) if search_term else (queryset, False)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.method in ('GET', 'HEAD') and super().has_view_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Comment)
class CommentAdmin(admin.ModelAdmin):
    list_display = ['id', 'post', 'author', 'status', 'created_at']
    list_filter = ['status']
    readonly_fields = [field.name for field in Comment._meta.fields]
    actions = ['hide_selected', 'restore_selected']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_delete_permission(self, request, obj=None):
        return False

    def apply_moderation(self, request, queryset, status):
        for comment in queryset:
            try:
                moderate_comment(request.user, comment, status)
            except (PermissionDenied, ValidationError) as exc:
                self.message_user(request, f'Comment {comment.pk} could not be moderated: {exc}', level=messages.ERROR)

    @admin.action(description='Hide selected comments')
    def hide_selected(self, request, queryset):
        self.apply_moderation(request, queryset, Comment.Status.HIDDEN)

    @admin.action(description='Restore selected comments after review')
    def restore_selected(self, request, queryset):
        self.apply_moderation(request, queryset, Comment.Status.PUBLISHED)


@admin.register(NewsComment)
class NewsCommentAdmin(admin.ModelAdmin):
    list_display = ['id', 'article_id', 'author', 'status', 'created_at']
    list_filter = ['status']
    search_fields = ['article_id', 'body', 'author__username']
    readonly_fields = [field.name for field in NewsComment._meta.fields]
    actions = ['hide_selected', 'restore_selected']

    def has_module_permission(self, request):
        return is_report_moderator(request.user)

    def has_view_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_change_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def apply_moderation(self, request, queryset, status):
        for comment in queryset:
            try:
                moderate_news_comment(request.user, comment, status)
            except (ValidationError, PermissionDenied) as exc:
                self.message_user(request, f'News comment {comment.pk} could not be moderated: {exc}', level=messages.ERROR)

    @admin.action(description='Hide selected news comments')
    def hide_selected(self, request, queryset):
        self.apply_moderation(request, queryset, NewsComment.Status.HIDDEN)

    @admin.action(description='Restore selected news comments')
    def restore_selected(self, request, queryset):
        self.apply_moderation(request, queryset, NewsComment.Status.PUBLISHED)


@admin.register(NewsLike)
class NewsLikeAdmin(admin.ModelAdmin):
    list_display = ['id', 'article_id', 'user', 'created_at']
    list_filter = ['created_at']
    readonly_fields = [field.name for field in NewsLike._meta.fields]
    actions = None

    def has_add_permission(self, request):
        return False

    def has_module_permission(self, request):
        return is_report_moderator(request.user)

    def has_view_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ['id', 'target_type', 'post', 'comment', 'reason', 'status', 'created_at']
    list_filter = ['status', 'reason']
    readonly_fields = ['reporter', 'post', 'comment', 'target_type', 'reason', 'details', 'status', 'created_at', 'updated_at']
    actions = ['mark_resolved', 'mark_dismissed', 'hide_reported']

    def has_module_permission(self, request):
        return is_report_moderator(request.user)

    def has_view_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_change_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def apply_reports(self, request, queryset, operation):
        for report in queryset:
            try:
                operation(request.user, report)
            except ValidationError:
                self.message_user(request, f'Report {report.pk} could not be processed; review its current state.', level=messages.ERROR)

    @admin.action(description='Resolve selected reports')
    def mark_resolved(self, request, queryset):
        self.apply_reports(request, queryset, lambda user, report: resolve_report(user, report, {'status': Report.Status.RESOLVED}))

    @admin.action(description='Dismiss selected reports')
    def mark_dismissed(self, request, queryset):
        self.apply_reports(request, queryset, lambda user, report: resolve_report(user, report, {'status': Report.Status.DISMISSED}))

    @admin.action(description='Hide only reported content')
    def hide_reported(self, request, queryset):
        self.apply_reports(request, queryset, hide_reported_content)


@admin.register(ModerationAppeal)
class ModerationAppealAdmin(admin.ModelAdmin):
    list_display = ['id', 'author', 'target_type', 'post', 'comment', 'status', 'reviewed_by', 'created_at']
    list_filter = ['status']
    readonly_fields = [field.name for field in ModerationAppeal._meta.fields]
    actions = ['uphold_appeals', 'restore_appeals']

    def has_module_permission(self, request):
        return is_report_moderator(request.user)

    def has_view_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_change_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def apply_decisions(self, request, queryset, outcome):
        for appeal in queryset:
            try:
                resolve_appeal(request.user, appeal, outcome)
            except (ValidationError, PermissionDenied) as exc:
                self.message_user(request, f'Appeal {appeal.pk} could not be processed: {exc}', level=messages.ERROR)

    @admin.action(description='Uphold selected hidden-content decisions')
    def uphold_appeals(self, request, queryset):
        self.apply_decisions(request, queryset, ModerationAppeal.Status.UPHELD)

    @admin.action(description='Restore selected appealed content')
    def restore_appeals(self, request, queryset):
        self.apply_decisions(request, queryset, ModerationAppeal.Status.RESTORED)


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ['id', 'actor', 'action', 'target_type', 'target_id', 'created_at']
    readonly_fields = ['actor', 'action', 'target_type', 'target_id', 'created_at', 'metadata']
    actions = None

    def has_add_permission(self, request):
        return False

    def has_module_permission(self, request):
        return is_report_moderator(request.user)

    def has_view_permission(self, request, obj=None):
        return is_report_moderator(request.user)

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(HiddenNewsArticle)
class HiddenNewsArticleAdmin(admin.ModelAdmin):
    list_display = ['article_id', 'title', 'source', 'hidden_by', 'created_at']
    search_fields = ['article_id', 'title', 'source']
    readonly_fields = [field.name for field in HiddenNewsArticle._meta.fields]
    actions = ['restore_selected']

    def has_module_permission(self, request):
        return is_post_operator(request.user)

    def has_view_permission(self, request, obj=None):
        return is_post_operator(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description='Restore selected hidden news articles')
    def restore_selected(self, request, queryset):
        for item in queryset:
            try:
                restore_news_article(request.user, item.article_id)
            except (NotFound, PermissionDenied, ValidationError) as exc:
                self.message_user(
                    request,
                    f'Hidden news article {item.article_id} could not be restored: {exc}',
                    level=messages.ERROR,
                )
