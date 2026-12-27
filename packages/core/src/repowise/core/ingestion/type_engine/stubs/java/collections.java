package java.util;

import java.io.Serializable;
import java.util.function.BiConsumer;
import java.util.function.BiFunction;
import java.util.function.Function;
import java.util.function.IntFunction;
import java.util.function.Predicate;
import java.util.function.UnaryOperator;
import java.util.stream.Stream;

public interface Iterator<E> { boolean hasNext(); E next(); default void remove(); }
public interface ListIterator<E> extends Iterator<E> { E previous(); boolean hasPrevious(); void set(E e); void add(E e); }
public interface Enumeration<E> { boolean hasMoreElements(); E nextElement(); }

public interface Collection<E> extends Iterable<E> {
  int size();
  boolean isEmpty();
  boolean contains(Object o);
  boolean add(E e);
  boolean remove(Object o);
  boolean addAll(Collection<? extends E> all);
  boolean removeAll(Collection<?> all);
  boolean containsAll(Collection<?> all);
  void clear();
  Object[] toArray();
  <T> T[] toArray(T[] into);
  default <T> T[] toArray(IntFunction<T[]> make);
  default boolean removeIf(Predicate<? super E> p);
  default Stream<E> stream();
  default Stream<E> parallelStream();
}
public interface List<E> extends Collection<E> {
  static <E> List<E> of(E... all);
  static <E> List<E> copyOf(Collection<? extends E> all);
  E get(int at);
  E set(int at, E e);
  void add(int at, E e);
  E remove(int at);
  int indexOf(Object o);
  List<E> subList(int from, int to);
  ListIterator<E> listIterator();
  ListIterator<E> listIterator(int at);
  default void sort(Comparator<? super E> by);
  default void replaceAll(UnaryOperator<E> by);
  default E getFirst();
  default E getLast();
}
public interface Set<E> extends Collection<E> {
  static <E> Set<E> of(E... all);
  static <E> Set<E> copyOf(Collection<? extends E> all);
}
public interface SortedSet<E> extends Set<E> { E first(); E last(); SortedSet<E> headSet(E to); SortedSet<E> tailSet(E from); }
public interface NavigableSet<E> extends SortedSet<E> { E floor(E e); E ceiling(E e); E lower(E e); E higher(E e); E pollFirst(); }
public interface Queue<E> extends Collection<E> { boolean offer(E e); E peek(); E poll(); E element(); E remove(); }
public interface Deque<E> extends Queue<E> {
  void addFirst(E e);
  void addLast(E e);
  void push(E e);
  E pop();
  E getFirst();
  E getLast();
  E peekFirst();
  E peekLast();
  E pollFirst();
  E pollLast();
  E removeFirst();
  E removeLast();
  Iterator<E> descendingIterator();
}

public abstract class AbstractCollection<E> implements Collection<E> {}
public abstract class AbstractList<E> extends AbstractCollection<E> implements List<E> {}
public abstract class AbstractSequentialList<E> extends AbstractList<E> {}
public abstract class AbstractSet<E> extends AbstractCollection<E> implements Set<E> {}
public abstract class AbstractQueue<E> extends AbstractCollection<E> implements Queue<E> {}
public interface RandomAccess {}
public class ArrayList<E> extends AbstractList<E> implements RandomAccess, Cloneable, Serializable {
  public ArrayList() {}
  public ArrayList(int size) {}
  public ArrayList(Collection<? extends E> all) {}
}
public class LinkedList<E> extends AbstractSequentialList<E> implements Deque<E>, Cloneable, Serializable {
  public LinkedList() {}
  public LinkedList(Collection<? extends E> all) {}
}
public class Vector<E> extends AbstractList<E> implements RandomAccess, Cloneable, Serializable {}
public class Stack<E> extends Vector<E> { public E push(E e); public E pop(); public E peek(); public boolean empty(); }
public class ArrayDeque<E> extends AbstractCollection<E> implements Deque<E>, Cloneable, Serializable {
  public ArrayDeque() {}
  public ArrayDeque(int size) {}
  public ArrayDeque(Collection<? extends E> all) {}
}
public class PriorityQueue<E> extends AbstractQueue<E> implements Serializable {}
public class HashSet<E> extends AbstractSet<E> implements Cloneable, Serializable {
  public HashSet() {}
  public HashSet(int size) {}
  public HashSet(Collection<? extends E> all) {}
}
public class LinkedHashSet<E> extends HashSet<E> {
  public LinkedHashSet() {}
  public LinkedHashSet(int size) {}
  public LinkedHashSet(Collection<? extends E> all) {}
}
public class TreeSet<E> extends AbstractSet<E> implements NavigableSet<E>, Cloneable, Serializable {
  public TreeSet() {}
  public TreeSet(Collection<? extends E> all) {}
  public TreeSet(Comparator<? super E> by) {}
}
public abstract class EnumSet<E extends Enum<E>> extends AbstractSet<E> implements Cloneable, Serializable {
  public static <E extends Enum<E>> EnumSet<E> noneOf(Class<E> c);
  public static <E extends Enum<E>> EnumSet<E> allOf(Class<E> c);
  public static <E extends Enum<E>> EnumSet<E> of(E one, E... rest);
  public static <E extends Enum<E>> EnumSet<E> copyOf(Collection<E> all);
}

public interface Map<K, V> {
  interface Entry<K, V> {
    static <K extends Comparable<? super K>, V> Comparator<Entry<K, V>> comparingByKey();
    static <K, V extends Comparable<? super V>> Comparator<Entry<K, V>> comparingByValue();
    K getKey();
    V getValue();
    V setValue(V v);
  }
  static <K, V> Map<K, V> of();
  static <K, V> Map<K, V> of(K k1, V v1);
  static <K, V> Map<K, V> of(K k1, V v1, K k2, V v2);
  static <K, V> Map<K, V> of(K k1, V v1, K k2, V v2, K k3, V v3);
  static <K, V> Map<K, V> of(K k1, V v1, K k2, V v2, K k3, V v3, K k4, V v4);
  static <K, V> Map<K, V> ofEntries(Entry<? extends K, ? extends V>... all);
  static <K, V> Entry<K, V> entry(K k, V v);
  static <K, V> Map<K, V> copyOf(Map<? extends K, ? extends V> m);
  int size();
  boolean isEmpty();
  V get(Object k);
  V put(K k, V v);
  V remove(Object k);
  void clear();
  void putAll(Map<? extends K, ? extends V> m);
  boolean containsKey(Object k);
  boolean containsValue(Object v);
  Set<K> keySet();
  Collection<V> values();
  Set<Entry<K, V>> entrySet();
  default V getOrDefault(Object k, V other);
  default V putIfAbsent(K k, V v);
  default V replace(K k, V v);
  default V computeIfAbsent(K k, Function<? super K, ? extends V> make);
  default V computeIfPresent(K k, BiFunction<? super K, ? super V, ? extends V> make);
  default V compute(K k, BiFunction<? super K, ? super V, ? extends V> make);
  default V merge(K k, V v, BiFunction<? super V, ? super V, ? extends V> both);
  default void forEach(BiConsumer<? super K, ? super V> each);
}
public interface SortedMap<K, V> extends Map<K, V> { K firstKey(); K lastKey(); SortedMap<K, V> headMap(K to); SortedMap<K, V> tailMap(K from); }
public interface NavigableMap<K, V> extends SortedMap<K, V> {
  Map.Entry<K, V> firstEntry();
  Map.Entry<K, V> lastEntry();
  Map.Entry<K, V> floorEntry(K k);
  Map.Entry<K, V> ceilingEntry(K k);
  Map.Entry<K, V> pollFirstEntry();
  K floorKey(K k);
  K ceilingKey(K k);
}
public abstract class AbstractMap<K, V> implements Map<K, V> {
  public static class SimpleEntry<K, V> implements Map.Entry<K, V>, Serializable {}
  public static class SimpleImmutableEntry<K, V> implements Map.Entry<K, V>, Serializable {}
}
public class HashMap<K, V> extends AbstractMap<K, V> implements Cloneable, Serializable {
  public HashMap() {}
  public HashMap(int size) {}
  public HashMap(Map<? extends K, ? extends V> m) {}
}
public class LinkedHashMap<K, V> extends HashMap<K, V> {
  public LinkedHashMap() {}
  public LinkedHashMap(int size) {}
  public LinkedHashMap(int size, float load, boolean byUse) {}
  public LinkedHashMap(Map<? extends K, ? extends V> m) {}
}
public class TreeMap<K, V> extends AbstractMap<K, V> implements NavigableMap<K, V>, Cloneable, Serializable {
  public TreeMap() {}
  public TreeMap(Comparator<? super K> by) {}
  public TreeMap(Map<? extends K, ? extends V> m) {}
}
public class EnumMap<K extends Enum<K>, V> extends AbstractMap<K, V> implements Cloneable, Serializable {}
public class IdentityHashMap<K, V> extends AbstractMap<K, V> implements Cloneable, Serializable {}
public class WeakHashMap<K, V> extends AbstractMap<K, V> {}
public abstract class Dictionary<K, V> {}
public class Hashtable<K, V> extends Dictionary<K, V> implements Map<K, V>, Cloneable, Serializable {}
public class Properties extends Hashtable<Object, Object> { public String getProperty(String k); public String getProperty(String k, String other); }
