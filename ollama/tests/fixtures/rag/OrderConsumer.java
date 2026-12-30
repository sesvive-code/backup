package delivery;
class OrderConsumer {
    @KafkaListener(topics = "orders.created")
    public void receive(OrderDto order) {
        System.out.println(order);
    }
}
