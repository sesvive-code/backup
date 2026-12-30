package demo;
@RestController
@RequestMapping("/orders")
class OrderController {
    private OrderService service;
    @PostMapping("/create")
    public OrderDto create(OrderDto order) {
        return service.createOrder(order);
    }
}
