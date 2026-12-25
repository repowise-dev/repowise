<?php
// Signatures of Symfony and Doctrine that hand on the application's own types: the
// container, repositories and collections.

namespace Symfony\Component\DependencyInjection {
    interface ContainerInterface extends \Psr\Container\ContainerInterface {
        /**
         * @template T
         * @param class-string<T>|string $id
         * @return T
         */
        public function get(string $id, int $invalidBehavior = 1);
    }
    class Container implements ContainerInterface {}
}

namespace Symfony\Bundle\FrameworkBundle\Test {
    abstract class KernelTestCase extends \PHPUnit\Framework\TestCase {
        /** @var \Symfony\Component\DependencyInjection\ContainerInterface */
        protected static $container;
        /** @return \Symfony\Component\DependencyInjection\ContainerInterface */
        protected static function getContainer() {}
    }
    abstract class WebTestCase extends KernelTestCase {}
}

namespace Psr\EventDispatcher {
    interface EventDispatcherInterface {
        /**
         * @template T
         * @param T $event
         * @return T
         */
        public function dispatch(object $event);
    }
}

namespace Symfony\Contracts\EventDispatcher {
    interface EventDispatcherInterface extends \Psr\EventDispatcher\EventDispatcherInterface {
        /**
         * @template T
         * @param T $event
         * @return T
         */
        public function dispatch(object $event, ?string $eventName = null);
    }
}

namespace Symfony\Component\EventDispatcher {
    interface EventDispatcherInterface extends \Symfony\Contracts\EventDispatcher\EventDispatcherInterface {}
    class EventDispatcher implements EventDispatcherInterface {}
}

namespace Doctrine\Common\Collections {
    /**
     * @template TKey
     * @template T
     * @extends \IteratorAggregate<TKey, T>
     */
    interface ReadableCollection extends \IteratorAggregate {
        /** @return T|null */
        public function get($key);
        /** @return T[] */
        public function getValues();
        /** @return T[] */
        public function toArray();
        /** @return T|false */
        public function first();
        /** @return T|false */
        public function last();
        /** @return T|false */
        public function current();
        /** @return T|false */
        public function next();
        /** @return T[] */
        public function slice(int $offset, ?int $length = null);
        /** @param callable(mixed, T): bool $p */
        public function exists($p): bool;
        /** @param callable(mixed, T): bool $p */
        public function forAll($p): bool;
        /**
         * @param callable(T, mixed): bool $p
         * @return Collection<TKey, T>
         */
        public function filter($p);
        /**
         * @template U
         * @param callable(T): U $func
         * @return Collection<TKey, U>
         */
        public function map($func);
        /**
         * @param callable(mixed, T): bool $p
         * @return T|null
         */
        public function findFirst($p);
        /**
         * @template R
         * @param callable(R, T): R $func
         * @param R $initial
         * @return R
         */
        public function reduce($func, $initial = null);
    }

    /**
     * @template TKey
     * @template T
     * @extends ReadableCollection<TKey, T>
     * @extends \ArrayAccess<TKey, T>
     */
    interface Collection extends ReadableCollection, \ArrayAccess {
        /** @return T|null */
        public function remove($key);
    }

    /**
     * @template TKey
     * @template T
     */
    interface Selectable {
        /** @return Collection<TKey, T> */
        public function matching($criteria);
    }

    /**
     * @template TKey
     * @template T
     * @implements Collection<TKey, T>
     * @implements Selectable<TKey, T>
     */
    class ArrayCollection implements Collection, Selectable {
        /** @param T[] $elements */
        public function __construct($elements = []) {}
    }
}

namespace Doctrine\Persistence {
    /**
     * @template T
     */
    interface ObjectRepository {
        /** @return T|null */
        public function find($id);
        /** @return T[] */
        public function findAll();
        /** @return T[] */
        public function findBy(array $criteria, ?array $orderBy = null, $limit = null, $offset = null);
        /** @return T|null */
        public function findOneBy(array $criteria);
    }
    interface ObjectManager {
        /**
         * @template T
         * @param class-string<T> $className
         * @return T|null
         */
        public function find($className, $id);
        /**
         * @template T
         * @param class-string<T> $className
         * @return ObjectRepository<T>
         */
        public function getRepository($className);
    }
    interface ManagerRegistry {
        /** @return ObjectManager */
        public function getManager($name = null);
        /** @return ObjectManager|null */
        public function getManagerForClass($class);
        /**
         * @template T
         * @param class-string<T> $persistentObject
         * @return ObjectRepository<T>
         */
        public function getRepository($persistentObject, $persistentManagerName = null);
    }
}

namespace Doctrine\ORM {
    interface EntityManagerInterface extends \Doctrine\Persistence\ObjectManager {
        /**
         * @template T
         * @param class-string<T> $className
         * @return EntityRepository<T>
         */
        public function getRepository($className);
        /**
         * @template T
         * @param class-string<T> $entityName
         * @return T|null
         */
        public function getReference($entityName, $id);
        /**
         * @template T
         * @param callable(static): T $func
         * @return T
         */
        public function wrapInTransaction($func);
    }
    class EntityManager implements EntityManagerInterface {}

    /**
     * @template T
     * @implements \Doctrine\Persistence\ObjectRepository<T>
     * @implements \Doctrine\Common\Collections\Selectable<int, T>
     */
    class EntityRepository implements \Doctrine\Persistence\ObjectRepository, \Doctrine\Common\Collections\Selectable {
        /** @return EntityManagerInterface */
        protected function getEntityManager() {}
    }

    /**
     * @template TKey
     * @template T
     * @implements \Doctrine\Common\Collections\Collection<TKey, T>
     */
    class PersistentCollection implements \Doctrine\Common\Collections\Collection {}
}

namespace Doctrine\Bundle\DoctrineBundle {
    class Registry implements \Doctrine\Persistence\ManagerRegistry {}
}

namespace Doctrine\Bundle\DoctrineBundle\Repository {
    /**
     * @template T
     * @extends \Doctrine\ORM\EntityRepository<T>
     */
    class ServiceEntityRepository extends \Doctrine\ORM\EntityRepository {}
}
