"""Order fixture for structural retrieval tests."""
class OrderProcessor:
    def create_order(self, order):
        """Persist the order through the repository."""
        return self.save_order(order)

    def save_order(self, order):
        return order
