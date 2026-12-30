from app.graph import cycles


def test_cycles_distinguish_revisiting_a_node_from_a_cycle():
    def edges(*pairs):
        return [{"source": a, "target": b} for a, b in pairs]
    assert cycles(edges((1, 2), (1, 3), (2, 4), (3, 4))) == []
    assert cycles(edges((1, 2), (2, 3), (3, 2))) == [[2, 3, 2]]
