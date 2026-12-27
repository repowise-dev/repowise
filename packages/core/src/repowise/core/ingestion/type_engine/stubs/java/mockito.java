package org.mockito;

import org.mockito.stubbing.OngoingStubbing;
import org.mockito.verification.VerificationMode;

public interface ScopedMock extends AutoCloseable {
  boolean isClosed();
  void close();
  void closeOnDemand();
}
public interface MockedStatic<T> extends ScopedMock {
  <S> OngoingStubbing<S> when(Verification call);
  default void verify(Verification call);
  void verify(Verification call, VerificationMode how);
  void reset();
  void clearInvocations();
  void verifyNoMoreInteractions();
  void verifyNoInteractions();
  interface Verification { void apply() throws Throwable; }
}
