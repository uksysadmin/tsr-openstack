
"""
================================================================================
FILE: horizon-plugin/dashboards/templatetags/protector_filters.py
================================================================================
Custom template filters (like tvault_filter.py).
"""

# --- dashboards/templatetags/protector_filters.py ---
from django import template
from django.template.defaultfilters import stringfilter

register = template.Library()


@register.filter(name='status_label')
def status_label(status):
    """Map PG status to Bootstrap label class."""
    mapping = {
        'active': 'label-success',
        'failed_over': 'label-warning',
        'failing_over': 'label-info',
        'failing_back': 'label-info',
        'error': 'label-danger',
        'deleting': 'label-default',
    }
    return mapping.get(status, 'label-default')


@register.filter(name='short_uuid')
@stringfilter
def short_uuid(value):
    """Display first 8 chars of a UUID."""
    return value[:8] + '...' if len(value) > 8 else value

