from django.db import models
from decimal import Decimal
from chaiflow_backend.hindi import HindiAutoFillMixin

class Category(HindiAutoFillMixin, models.Model):
    HINDI_FIELDS = {'name': ('name_hi', 'category')}

    name = models.CharField(max_length=100)
    name_hi = models.CharField(max_length=500, blank=True, default='', help_text='Hindi, auto-filled on save; can be edited.')
    description = models.TextField(blank=True, null=True)

    def __str__(self):
        return self.name

class Product(HindiAutoFillMixin, models.Model):
    HINDI_FIELDS = {'name': ('name_hi', 'product')}

    name = models.CharField(max_length=200)
    name_hi = models.CharField(max_length=500, blank=True, default='', help_text='Hindi, auto-filled on save; can be edited.')
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, related_name='products')
    price = models.DecimalField(max_digits=10, decimal_places=2)
    cost_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Configurable purchase/production cost price. Used for COGS calculations."
    )
    unit = models.CharField(max_length=50, default='Pc', blank=True)
    description = models.TextField(blank=True, null=True)
    image_url = models.URLField(blank=True, null=True)
    is_available = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name
