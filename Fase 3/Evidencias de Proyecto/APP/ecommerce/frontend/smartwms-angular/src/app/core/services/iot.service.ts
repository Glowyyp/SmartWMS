// core/services/iot.service.ts
// Servicio Angular para consumir telemetría real desde SmartWMS IoT Telemetry Service (Cloud Run)

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '../../../environments/environment';

export interface IotTelemetryReading {
  id: number;
  mac_address: string;
  location_id: number | null;
  location_code: string | null;
  location_name: string | null;
  temperature: number | null;
  humidity: number | null;
  motion_detected: boolean;
  created_at: string;
}

export interface IotHealthResponse {
  status: string;
  service: string;
}

@Injectable({ providedIn: 'root' })
export class IotService {
  private readonly baseUrl = environment.iotApiUrl;

  constructor(private http: HttpClient) {}

  getLatest(limit = 20): Observable<IotTelemetryReading[]> {
    const params = new HttpParams().set('limit', String(limit));
    return this.http.get<IotTelemetryReading[]>(`${this.baseUrl}/iot/latest`, { params });
  }

  getHealth(): Observable<IotHealthResponse> {
    return this.http.get<IotHealthResponse>(`${this.baseUrl}/health`);
  }
}
