// core/interceptors/auth.interceptor.ts
// Interceptor HTTP que inyecta automáticamente el JWT en cada request saliente

import { HttpInterceptorFn, HttpErrorResponse } from '@angular/common/http';
import { inject } from '@angular/core';
import { AuthService } from '../services/auth.service';
import { environment } from '../../../environments/environment';
import { catchError } from 'rxjs/operators';
import { throwError } from 'rxjs';

/**
 * Interceptor funcional (Angular 17+).
 * Clona cada request saliente y añade el header Authorization: Bearer <token>.
 * Si el backend responde 401 Unauthorized (token expirado), desloguea y redirige.
 * Excluye llamadas al microservicio público de telemetría IoT para evitar preflights innecesarios o deslogueos.
 */
export const authInterceptor: HttpInterceptorFn = (req, next) => {
  if (environment.iotApiUrl && req.url.startsWith(environment.iotApiUrl)) {
    return next(req);
  }

  const authService = inject(AuthService);
  const token = authService.getToken();

  const authReq = token
    ? req.clone({
        setHeaders: {
          Authorization: `Bearer ${token}`,
          'X-Client-Type': 'web',
        },
      })
    : req.clone({
        setHeaders: {
          'X-Client-Type': 'web',
        },
      });

  return next(authReq).pipe(
    catchError((error: HttpErrorResponse) => {
      if (error.status === 401 && !req.url.includes('/api/auth/login')) {
        authService.logout();
      }
      return throwError(() => error);
    })
  );
};
