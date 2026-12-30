package demo;
interface OrderRepository extends JpaRepository<OrderEntity, Long> {
    OrderEntity save(OrderDto order);
}
