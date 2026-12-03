// features/inventory/inventory.component.ts
// Vista del inventario de productos con tabla filtrable y estado de stock

import { Component, OnInit, OnDestroy, signal, computed } from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterModule } from '@angular/router';
import { FormsModule } from '@angular/forms';
import { Subscription, interval, of } from 'rxjs';
import { exhaustMap, catchError, filter } from 'rxjs/operators';

// Angular Material
import { MatCardModule } from '@angular/material/card';
import { MatIconModule } from '@angular/material/icon';
import { MatButtonModule } from '@angular/material/button';
import { MatToolbarModule } from '@angular/material/toolbar';
import { MatTableModule } from '@angular/material/table';
import { MatInputModule } from '@angular/material/input';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatChipsModule } from '@angular/material/chips';
import { MatBadgeModule } from '@angular/material/badge';
import { MatTooltipModule } from '@angular/material/tooltip';
import { MatProgressBarModule } from '@angular/material/progress-bar';
import {
  InventoryService,
  ProductInventory,
  StockStatus,
  STOCK_DEDUCTION_REASONS,
  resolveStockStatus,
  getStockStatusLabel,
} from '../../core/services/inventory.service';
import { AuthService } from '../../core/services/auth.service';
import { MatDialogModule, MatDialog } from '@angular/material/dialog';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';

@Component({
  selector: 'app-inventory',
  standalone: true,
  imports: [
    CommonModule,
    RouterModule,
    FormsModule,
    MatCardModule,
    MatIconModule,
    MatButtonModule,
    MatToolbarModule,
    MatTableModule,
    MatInputModule,
    MatFormFieldModule,
    MatChipsModule,
    MatBadgeModule,
    MatTooltipModule,
    MatProgressBarModule,
    MatDialogModule,
    MatSnackBarModule,
  ],
  templateUrl: './inventory.component.html',
  styleUrls: ['./inventory.component.scss'],
})
export class InventoryComponent implements OnInit, OnDestroy {
  private pollSub?: Subscription;
  displayedColumns = ['sku', 'product_name', 'stock_quantity', 'available_qty', 'reserved_qty', 'pending_quantity', 'dimensions', 'status', 'actions'];
  readonly deductionReasons = STOCK_DEDUCTION_REASONS;

  // Modal Restar stock
  showDeductModal = signal(false);
  deductProductId = signal<number | null>(null);
  deductQuantity = signal<number>(1);
  deductReasonCategory = signal<string>('');
  deductReasonDetail = signal<string>('');
  deductConfirmStep = signal<boolean>(false);
  deductSubmitting = signal<boolean>(false);
  deductError = signal<string>('');
  private deductIdempotencyKey = '';

  deductSelectedProduct = computed<ProductInventory | null>(() => {
    const id = this.deductProductId();
    if (id === null) return null;
    return this.allProducts().find((p) => p.id === id) ?? null;
  });

  searchQuery = signal('');
  statusFilter = signal<'' | StockStatus>('');

  allProducts = signal<ProductInventory[]>([]);

  filteredProducts = computed(() => {
    const q = this.searchQuery().toLowerCase().trim();
    const status = this.statusFilter();
    return this.allProducts().filter((p) => {
      const matchesQuery =
        !q ||
        p.sku.toLowerCase().includes(q) ||
        p.product_name.toLowerCase().includes(q);
      const matchesStatus = !status || this.getStockStatus(p) === status;
      return matchesQuery && matchesStatus;
    });
  });

  criticalStockCount = computed(() =>
    this.allProducts().filter((p) => this.getStockStatus(p) === 'critical').length
  );

  warningStockCount = computed(() =>
    this.allProducts().filter((p) => this.getStockStatus(p) === 'warning').length
  );

  healthyStockCount = computed(() =>
    this.allProducts().filter((p) => this.getStockStatus(p) === 'healthy').length
  );

  get lowStockCount(): number {
    return this.criticalStockCount();
  }

  constructor(
    private authService: AuthService,
    private inventoryService: InventoryService,
    private dialog: MatDialog,
    private snackBar: MatSnackBar
  ) {}

  ngOnInit(): void {
    this.loadProducts();
    this.pollSub = interval(1000).pipe(
      filter(() => typeof document === 'undefined' || !document.hidden),
      exhaustMap(() =>
        this.inventoryService.getProducts().pipe(catchError(() => of(null)))
      )
    ).subscribe({
      next: (data) => {
        if (data && JSON.stringify(this.allProducts()) !== JSON.stringify(data)) {
          this.allProducts.set(data);
        }
      },
    });
  }

  ngOnDestroy(): void {
    this.pollSub?.unsubscribe();
  }

  loadProducts(): void {
    this.inventoryService.getProducts().subscribe((data) => {
      this.allProducts.set(data);
    });
  }

  getStockStatus(product: ProductInventory): StockStatus {
    return resolveStockStatus(product);
  }

  getStockStatusLabel(product: ProductInventory): string {
    return getStockStatusLabel(this.getStockStatus(product));
  }

  getStockProgress(product: ProductInventory): number {
    const max = Math.max(1, product.reorder_point * 5);
    return Math.min((product.available_qty / max) * 100, 100);
  }

  openDeductModal(product?: ProductInventory): void {
    const target = product ?? this.allProducts().find((p) => p.available_qty > 0) ?? this.allProducts()[0] ?? null;
    this.deductProductId.set(target ? target.id : null);
    this.deductQuantity.set(1);
    this.deductReasonCategory.set('');
    this.deductReasonDetail.set('');
    this.deductConfirmStep.set(false);
    this.deductSubmitting.set(false);
    this.deductError.set('');
    this.deductIdempotencyKey = this.generateIdempotencyKey();
    this.showDeductModal.set(true);
  }

  closeDeductModal(): void {
    if (this.deductSubmitting()) return;
    this.showDeductModal.set(false);
    this.deductConfirmStep.set(false);
    this.deductError.set('');
  }

  onDeductProductChange(productId: number | string): void {
    const parsed = Number(productId);
    this.deductProductId.set(Number.isFinite(parsed) && parsed > 0 ? parsed : null);
    this.deductQuantity.set(1);
    this.deductConfirmStep.set(false);
    this.deductError.set('');
  }

  validateDeductForm(): string | null {
    const prod = this.deductSelectedProduct();
    if (!prod) return 'Selecciona un producto válido.';
    const qty = Number(this.deductQuantity());
    if (!Number.isInteger(qty) || qty <= 0) return 'La cantidad a retirar debe ser un entero mayor a cero.';
    if (qty > prod.available_qty) {
      return `No puedes retirar ${qty} unidad(es). Disponible para retiro: ${prod.available_qty} (stock físico: ${prod.stock_quantity}, reservado: ${prod.reserved_qty}).`;
    }
    const cat = this.deductReasonCategory().trim();
    if (!cat) return 'Debes seleccionar un motivo obligatorio.';
    if (cat === 'Retiro por otro motivo' && !this.deductReasonDetail().trim()) {
      return 'Debes especificar el motivo personalizado.';
    }
    return null;
  }

  proceedDeductConfirmation(): void {
    const err = this.validateDeductForm();
    if (err) {
      this.deductError.set(err);
      return;
    }
    this.deductError.set('');
    this.deductConfirmStep.set(true);
  }

  confirmDeductStock(): void {
    if (this.deductSubmitting()) return;
    const err = this.validateDeductForm();
    if (err) {
      this.deductError.set(err);
      this.deductConfirmStep.set(false);
      return;
    }
    const prod = this.deductSelectedProduct()!;
    this.deductSubmitting.set(true);
    this.deductError.set('');

    this.inventoryService
      .deductStock(prod.id, {
        quantity: Number(this.deductQuantity()),
        reason_category: this.deductReasonCategory().trim(),
        reason_detail: this.deductReasonDetail().trim() || null,
        idempotency_key: this.deductIdempotencyKey,
      })
      .subscribe({
        next: (res) => {
          this.allProducts.update((list) =>
            list.map((item) => (item.id === res.product.id ? res.product : item))
          );
          this.deductSubmitting.set(false);
          this.showDeductModal.set(false);
          this.deductConfirmStep.set(false);
          this.snackBar.open(`✅ ${res.message}`, 'OK', { duration: 5000 });
        },
        error: (httpErr) => {
          this.deductSubmitting.set(false);
          this.deductConfirmStep.set(false);
          this.deductError.set(httpErr?.error?.detail ?? 'No se pudo registrar la baja de stock.');
        },
      });
  }

  private generateIdempotencyKey(): string {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return `deduct-${crypto.randomUUID()}`;
    }
    return `deduct-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  }

  logout(): void {
    this.authService.logout();
  }
}
