package demo;
@Service
class OrderService implements OrderOperations {
    private OrderRepository repository;
    private KafkaTemplate kafka;
    public OrderDto createOrder(OrderDto order) {
        repository.save(order);
        kafka.send("orders.created", order);
        return order;
    }
}
