import { useAuth } from '../../context/AuthContext';
import { IndividualUsersAdminPanel } from '../../components/admin/IndividualUsersAdminPanel';

/** Individual users route: passes the signed-in admin so they cannot deactivate themselves (unchanged). */
export function AdminUsersPage() {
  const { user } = useAuth();
  return <IndividualUsersAdminPanel currentUserId={user?.id} />;
}
