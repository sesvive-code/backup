import { Component, ElementRef, effect, input, viewChild } from '@angular/core';
import cytoscape from 'cytoscape';

export type Dependency = { source: number; target: number; relation: string };

@Component({
  selector: 'sesvive-answer-graph',
  template: '<div #plot class="graph" role="img" aria-label="Dependency graph"></div>',
})
export class AnswerGraph {
  readonly relationships = input.required<Dependency[]>();
  readonly sources = input<{ entity_id?: number; code?: string }[]>();
  private readonly plot = viewChild<ElementRef<HTMLDivElement>>('plot');

  constructor() {
    effect(onCleanup => {
      const host = this.plot()?.nativeElement;
      const dependencies = this.relationships().filter(edge => edge.source != null && edge.target != null);
      const labels = new Map((this.sources() ?? []).flatMap(item =>
        item.entity_id && item.code ? [[item.entity_id, item.code] as const] : []
      ));
      if (!host || !dependencies.length) return;
      const ids = new Set(dependencies.flatMap(edge => [edge.source, edge.target]));
      const chart = cytoscape({
        container: host,
        elements: [
          ...[...ids].map(id => ({ data: { id: String(id), label: labels.get(id) ?? 'Record ' + id } })),
          ...dependencies.map((edge, index) => ({
            data: { id: 'relation-' + index, source: String(edge.source), target: String(edge.target) },
          })),
        ],
        style: [
          { selector: 'node', style: { 'background-color': '#032A82', label: 'data(label)', 'font-size': 10, 'text-valign': 'bottom' } },
          { selector: 'edge', style: { 'line-color': '#00A0B0', 'target-arrow-color': '#00A0B0', 'target-arrow-shape': 'triangle', 'curve-style': 'bezier' } },
        ],
        layout: { name: 'cose', animate: false, padding: 24 },
      });
      onCleanup(() => chart.destroy());
    });
  }
}
