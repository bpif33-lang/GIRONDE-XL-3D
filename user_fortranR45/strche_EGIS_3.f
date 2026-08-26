	  
C                       *****************
                        SUBROUTINE STRCHE
C                       *****************
C
C***********************************************************************
C  BIEF VERSION 5.2           01/10/96    J-M HERVOUET (LNH) 30 87 80 18
C
C***********************************************************************
!
! Frottement figé idem GXL avec modification de la rugosité sur la partie
! océanique.
!
C***********************************************************************
C      FONCTION : CALCUL DU COEFFICIENT DE FROTTEMENT SUR LE FOND.
C                 SI IL  EST VARIABLE EN ESPACE.
C
C      CE SOUS-PROGRAMME EST SIMPLEMENT UN MODELE.
C      IL DOIT ETRE REMPLI PAR L'UTILISATEUR.
C
C-----------------------------------------------------------------------
C
C      FUNCTION: SETTING THE FRICTION COEFFICIENT IF IT IS VARIABLE
C                IN SPACE.
C
C      ONLY AN EXAMPLE IS GIVEN HERE, MUST BE IMPLEMENTED BY THE USER.
C      COMMENTS CEX MUST BE REMOVED TO IMPLEMENT THE EXAMPLE.
C
C-----------------------------------------------------------------------
C                             ARGUMENTS
C .________________.____.______________________________________________.
C |      NOM       |MODE|                   ROLE                       |
C |________________|____|______________________________________________|
C |    CF          |<-- |  COEFFICIENT DE FROTTEMENT                   |
C |    X,Y         | -->|  COORDONNEE DU MAILLAGE .                    |
C |    NPOIN       | -->|  NOMBRE DE POINTS DU MAILLAGE                |
C |    PRIVE       | -->|  TABLEAU DE TRAVAIL DEFINI DANS PRINCI       |
C |    ZF          | -->|  COTE DU FOND                                |
C |    KFROT       | -->|  LOI DE FROTTEMENT (LINEAIRE,CHEZY,STRICKLER)|
C |    FFON        | -->|  COEFFICIENT DE FROTTEMENT ASSOCIE A LA LOI  |
C |    MESH        | -->|  BLOC DES ENTIERS DU MAILLAGE.
C |________________|____|______________________________________________|
C MODE : -->(DONNEE NON MODIFIEE), <--(RESULTAT), <-->(DONNEE MODIFIEE)
C
C-----------------------------------------------------------------------
C
C  APPELE PAR : PREDAT
C
C  SOUS-PROGRAMME APPELE : OV
C
C**********************************************************************
C
      USE BIEF
C
C     DECLARATIONS MUST BE ADAPTED TO EVERY CODE
C     EXAMPLE OF TELEMAC2D HERE
C
      USE DECLARATIONS_TELEMAC3D
      USE DECLARATIONS_TELEMAC
	  USE DECLARATIONS_SPECIAL
      IMPLICIT NONE
!      INTEGER LNG,LU
!      COMMON/INFO/LNG,LU


C
      INTEGER I
	   DOUBLE PRECISION  KF1,KF2,KF3,KF4,KF5,KF6,KF7,KF8,KF9
C      INTEGER, INTENT(IN) :: NPOIN2
C      DOUBLE PRECISION, DIMENSION(NPOIN2), INTENT(INOUT) :: ZF
C      DOUBLE PRECISION, DIMENSION(NPOIN2), INTENT(IN) :: X,Y 
C      TYPE (BIEF_MESH), INTENT(INOUT) :: MESH2D
C
C-----------------------------------------------------------------------
C
C
!   spring (Strickler)
!              KF1=47.5
!	      KF2=100
!	     KF3=100
!	     KF4=55
!	     KF5=60
!	     KF6=46
!		  KF7=60
!	     KF8=50
!	     KF9=40
!
! --- Modif EGIS -------------------------------------------------------
!
! Définition des nouvelles rugosités (m) par secteur
!
!		 KF1=1.5
         KF1=1.D-3		 	   			  
		 
		 KF2=2.D-3
		 
!	     KF3=2.E-3
         KF3=1.E-4
		 
!	     KF4=2.E-3
         KF4=1.E-5
		 
!	     KF5=2.E-3
         KF5=1.E-5
		 
	     KF6=7.3E-2         
		 
         KF7=1.E-5
		 
         KF8=1.E-5
		 
	     KF9=7.3E-2 
!
! --- Fin modif EGIS ---------------------------------------------------		 
		 
	    DO I=1,NPOIN2

         if (Y(I)-X(I).ge.6098000.d0.or.X(I).lt.387000) then
!        maritime
          RUGOF%R(I) = KF1
         elseif (Y(I).gt.6475000.and.X(I).gt.380000) then
!		 central
          RUGOF%R(I) = KF2
		 elseif (Y(I).gt.6455000.and.X(I).gt.380000) then
!		 central
          RUGOF%R(I) = KF3
		 elseif (Y(I).gt.6438000.and.X(I).gt.380000) then
!		 central
          RUGOF%R(I) = KF4
         elseif (X(I).ge.421600.and.Y(I).ge.6419710
     &  .and.X(I).lt.450000)		then
!        Dordogne aval	 
          RUGOF%R(I)= KF5
         elseif (X(I).ge.450000.and.Y(I).lt.6426000
     &  .and.Y(I).gt.6414000) then
!        Dordogne amont	 
          RUGOF%R(I) = KF6
        elseif (X(I).ge.417927.and.X(I).lt.426000
     &  .and.Y(I).lt.6441600) then
!        Garonne aval	 
         RUGOF%R(I) = KF7
		elseif (X(I).gt.426000.and.Y(I).gt.6392000) then
         RUGOF%R(I) = KF8
        else
!        Garonne amont		
         RUGOF%R(I) = KF9
        endif


      ENDDO
 

      

C      if (y(i)-x(i).ge.15000.d0) then
C          RUGOF%R(I) = 0.1D0
c        print *,CHESTR%R(I)
c pk 60 -80
C         elseif (y(i)-x(i).lt.15000d0.and.y(i).ge.350000.d0) then
C         RUGOF%R(I) = 6.D-4
c pk 40-60
C         elseif (y(i).lt.350000.d0.and.y(i).ge.322000.d0) then
C          RUGOF%R(I) = 6.E-4
c pk 20-40
C         elseif (y(i).le.322000.d0.and.y(i).gt.302000.d0) then
C          RUGOF%R(I) = 1.E-5
c pk 0-20
C        elseif (y(i).lt.302000.d0.and.y(i).ge.282000.d0
C     *  .and.x(i).lt.374000.d0) then

C          RUGOF%R(I) = 1E-5 
c pk -20 0
C      elseif (y(i).le.282000.d0.and.y(i).gt.268000
C     *  .and.x(i).lt.384000.d0) then
C          RUGOF%R(I) =7.1E-5
c pk -20 -40
C      elseif (y(i).le.268000.d0.and.x(i).lt.394000) then
C          RUGOF%R(I) =2.9E-3
c  pk -40 -60
C        elseif (y(i).le.268000.d0.and.x(i).gt.394000) then
C          RUGOF%R(I) =2.5E-3
c  dordogne
C       elseif (y(i).lt.302000.d0.and.y(i).ge.282000.d0
C     *  .and.x(i).gt.378000.d0.and.x(i).lt.385758.d0) then

C          RUGOF%R(I) =7.5D-3
C       elseif (y(i).lt.302000.d0.and.y(i).ge.282000.d0
C     *  .and.x(i).gt.385758.d0) then

C          RUGOF%R(I) =1.D-4
C        else
C          RUGOF%R(I) = 0.0001 
C        endif    


!      ENDDO
C
C
C-----------------------------------------------------------------------
C
C
C-----------------------------------------------------------------------
C
C
CEX   INTEGER I
C
C-----------------------------------------------------------------------
C
C     HERE A CONSTANT VALUE OF FRICTION IS GIVEN
C
C      DO I=1,NPOIN2
C         CF%R(I) = 60.D0
C      END DO
C
C-----------------------------------------------------------------------
C
C     COMMENTS HERE MAY BE CHANGED
C
C      IF(LNG.EQ.1) THEN
C        WRITE(LU,*) 'STRCHE (BIEF) : PAS DE MODIFICATION DU FROTTEMENT'
C        WRITE(LU,*)
C      ENDIF
C      IF(LNG.EQ.2) THEN
C        WRITE(LU,*) 'STRCHE (BIEF): NO MODIFICATION OF FRICTION'
C        WRITE(LU,*)
C      ENDIF
C
C-----------------------------------------------------------------------
C
      RETURN
      END          

