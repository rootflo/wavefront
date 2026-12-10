import { ConfigurationActions } from './configuration.ts';
import { DatasourceActions } from './datasource.ts';
import { HttpClient } from './http.ts';
import type { FloActionsOptions } from './types.ts';

export class FloActions {
  readonly datasource: DatasourceActions;
  readonly configuration: ConfigurationActions;

  constructor(options: FloActionsOptions) {
    if (!options?.baseUrl) throw new TypeError('FloActions: baseUrl is required');
    const http = new HttpClient(options.baseUrl, options.headers, options.fetch);
    this.datasource = new DatasourceActions(http);
    this.configuration = new ConfigurationActions(http);
  }
}
