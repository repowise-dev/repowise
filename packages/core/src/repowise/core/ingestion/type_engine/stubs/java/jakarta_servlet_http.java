package jakarta.servlet.http;

import jakarta.servlet.ServletRequest;
import jakarta.servlet.ServletResponse;
import java.util.Collection;
import java.util.Enumeration;

public interface HttpServletRequest extends ServletRequest { String getHeader(String name); Enumeration<String> getHeaders(String name); Enumeration<String> getHeaderNames(); int getIntHeader(String name); String getMethod(); String getPathInfo(); String getContextPath(); String getServletPath(); String getQueryString(); String getRequestURI(); StringBuffer getRequestURL(); String getRemoteUser(); String getAuthType(); java.security.Principal getUserPrincipal(); HttpSession getSession(); HttpSession getSession(boolean make); Cookie[] getCookies(); boolean isUserInRole(String role); }
public interface HttpServletResponse extends ServletResponse { int getStatus(); String getHeader(String name); Collection<String> getHeaders(String name); Collection<String> getHeaderNames(); boolean containsHeader(String name); }
public interface HttpSession { Object getAttribute(String name); Enumeration<String> getAttributeNames(); String getId(); boolean isNew(); }
public class Cookie implements Cloneable, java.io.Serializable { public String getName(); public String getValue(); public String getPath(); public String getDomain(); public int getMaxAge(); }
