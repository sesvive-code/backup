import { bootstrapApplication } from '@angular/platform-browser';
import { provideHttpClient } from '@angular/common/http';
import { provideRouter } from '@angular/router';
import { App, Workspace } from './app/workspace';
import { RatebookExplorer } from './app/ratebook-explorer';
import { AiWorkspace } from './app/ai-workspace';

bootstrapApplication(App, {
  providers: [provideHttpClient(), provideRouter([
    { path: '', pathMatch: 'full', redirectTo: 'agent' },
    { path: 'agent', component: AiWorkspace },
    { path: 'ratebooks', component: RatebookExplorer },
    { path: 'comparison', component: Workspace, data: { page: 'comparison' } },
    { path: 'migration', component: Workspace, data: { page: 'migration' } },
    { path: 'knowledge', component: Workspace, data: { page: 'ingestion' } },
    { path: '**', redirectTo: 'agent' },
  ])],
}).catch(console.error);
