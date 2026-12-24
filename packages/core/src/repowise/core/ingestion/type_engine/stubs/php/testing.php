<?php
// Signatures of test libraries that hand on the class a test asks for.

namespace PHPUnit\Framework {
    abstract class TestCase {
        /**
         * @template T
         * @param class-string<T> $type
         * @return MockObject\MockObject&T
         */
        public function createMock(string $type) {}
        /**
         * @template T
         * @param class-string<T> $type
         * @return MockObject\MockObject&T
         */
        public function createConfiguredMock(string $type, array $configuration) {}
        /**
         * @template T
         * @param class-string<T> $type
         * @return MockObject\MockObject&T
         */
        public function createPartialMock(string $type, array $methods) {}
        /**
         * @template T
         * @param class-string<T> $type
         * @return MockObject\Stub&T
         */
        public static function createStub(string $type) {}
        /**
         * @template T
         * @param class-string<T> $type
         * @return MockObject\Stub&T
         */
        public static function createConfiguredStub(string $type, array $configuration) {}
        /**
         * @template T
         * @param class-string<T> $className
         * @return MockObject\MockBuilder<T>
         */
        public function getMockBuilder(string $className) {}
        /**
         * @template T
         * @param class-string<T> $originalClassName
         * @return MockObject\MockObject&T
         */
        public function getMockForAbstractClass($originalClassName) {}
        /**
         * @template T
         * @param class-string<T> $classOrInterface
         * @return \Prophecy\Prophecy\ObjectProphecy<T>
         */
        public function prophesize($classOrInterface = null) {}
    }
}

namespace PHPUnit\Framework\MockObject {
    interface Stub {}
    interface MockObject extends Stub {}
    /**
     * @template T
     */
    class MockBuilder {
        /** @return MockObject&T */
        public function getMock() {}
        /** @return MockObject&T */
        public function getMockForAbstractClass() {}
        /** @return static */
        public function onlyMethods($methods) {}
        /** @return static */
        public function addMethods($methods) {}
        /** @return static */
        public function setMethods($methods = null) {}
        /** @return static */
        public function setMethodsExcept($methods = []) {}
        /** @return static */
        public function setConstructorArgs($arguments) {}
        /** @return static */
        public function setMockClassName($name) {}
        /** @return static */
        public function disableOriginalConstructor() {}
        /** @return static */
        public function enableOriginalConstructor() {}
        /** @return static */
        public function disableOriginalClone() {}
        /** @return static */
        public function enableOriginalClone() {}
        /** @return static */
        public function disableAutoload() {}
        /** @return static */
        public function disableArgumentCloning() {}
        /** @return static */
        public function disableAutoReturnValueGeneration() {}
        /** @return static */
        public function enableAutoReturnValueGeneration() {}
        /** @return static */
        public function enableProxyingToOriginalMethods() {}
        /** @return static */
        public function setProxyTarget($object) {}
        /** @return static */
        public function allowMockingUnknownTypes() {}
        /** @return static */
        public function disallowMockingUnknownTypes() {}
    }
}

namespace Prophecy {
    class Prophet {
        /**
         * @template T
         * @param class-string<T> $classOrInterface
         * @return Prophecy\ObjectProphecy<T>
         */
        public function prophesize($classOrInterface = null) {}
    }
}

namespace Prophecy\Prophecy {
    /**
     * @template T
     */
    class ObjectProphecy {
        /** @return T */
        public function reveal() {}
        /** @return static */
        public function willImplement($interface) {}
    }
}

namespace Prophecy\PhpUnit {
    trait ProphecyTrait {
        /**
         * @template T
         * @param class-string<T> $classOrInterface
         * @return \Prophecy\Prophecy\ObjectProphecy<T>
         */
        public function prophesize($classOrInterface = null) {}
    }
}

namespace {
    class Mockery {
        /**
         * @template T
         * @param class-string<T>|T $class
         * @return \Mockery\MockInterface&T
         */
        public static function mock($class, ...$args) {}
        /**
         * @template T
         * @param class-string<T>|T $class
         * @return \Mockery\MockInterface&T
         */
        public static function spy($class, ...$args) {}
    }
}

namespace Mockery {
    interface LegacyMockInterface {
        /** @return static */
        public function makePartial();
        /** @return static */
        public function shouldAllowMockingProtectedMethods();
        /** @return static */
        public function shouldIgnoreMissing($returnValue = null, $recursive = false);
    }
    interface MockInterface extends LegacyMockInterface {}
}
